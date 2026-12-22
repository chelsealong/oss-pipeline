#!/usr/bin/env python3
"""Local detection services. The worker's health gates every model call."""
import argparse
import importlib.util
import json
import signal
import time
import runtime as rt

def discover(once=False):
    """GitHub-only five-second loop, independent of semantic/model latency."""
    import scan,watch
    keys=[k for k,v in scan.REPOS.items() if not v.get('paused')]
    seen=watch.load_seen();bootstrap=not seen;wide=True
    with rt.lock('discover'):
        while True:
            started=time.monotonic()
            rt.setmeta('detector_heartbeat',time.time())
            try:
                if rt.config().get('enabled'):
                    watch.sweep(keys,seen,100 if wide else 5,bootstrap,vetting=False)
                    watch.save_seen(seen);bootstrap=False;wide=False
                    rt.setmeta('discovery_last_success',time.time())
            except Exception as error:
                rt.setmeta('discovery_error',{'at':time.time(),'error':str(error)[:500]})
            if once:return
            time.sleep(max(.1,5-(time.monotonic()-started)))

def main():
    ap=argparse.ArgumentParser();ap.add_argument('role',choices=['discover','watch','prwatch','health']);ap.add_argument('--once',action='store_true');args=ap.parse_args()
    if args.role=='health':
        print(json.dumps(rt.status(),indent=2));return
    if args.role=='discover':return discover(args.once)
    with rt.lock(args.role):
        if args.role=='watch':
            import scan, watch
            keys=[k for k,v in scan.REPOS.items() if not v.get('paused')]
            seen=watch.load_seen();bootstrap=not seen
            watch.migrate_screening_waits()
            last_drain=0;last_scan=0;scan_index=0;last_capture=0;last_pending_vet=0;last_hold_check=0
        else:
            spec=importlib.util.spec_from_file_location('prwatch',rt.ROOT/'watch-prs.py')
            wp=importlib.util.module_from_spec(spec);spec.loader.exec_module(wp)
            seen=wp.load_seen()
        while True:
            rt.setmeta(args.role+'_heartbeat',time.time())
            decoupled=rt.config().get('decouple_discovery',False)
            if args.role=='watch' and not decoupled:rt.setmeta('detector_heartbeat',time.time())
            try:
                # Discovery must continue while workers are busy. Admission
                # remains separately bounded by room()/enqueue().
                is_ready=rt.ready()[0]
                if args.role=='watch' and (is_ready or rt.config().get('enabled')) and time.time()-last_hold_check>60:
                    import task_recovery
                    last_hold_check=time.time()
                    task_recovery.refresh_publication_holds()
                if args.role=='watch' and not is_ready and rt.config().get('enabled'):
                    # No model calls while paused. Capture a wider GitHub-only
                    # window so quota resets do not leave only five new issues.
                    if not decoupled and time.time()-last_capture>60:
                        last_capture=time.time()  # Back off failed captures too.
                        watch.sweep(keys,seen,100,bootstrap,vetting=False)
                        watch.save_seen(seen);bootstrap=False;last_capture=time.time()
                elif args.role=='prwatch' and not is_ready and rt.config().get('enabled'):
                    # Even if the subscription is exhausted, retain assigned issues.
                    import adk_followup
                    if adk_followup.REPO in wp.upstreams():
                        for issue in wp._issue_search(f'assignee:{wp.ME} repo:{adk_followup.REPO}'):
                            if issue['_repo'] == adk_followup.REPO:
                                adk_followup.observe(issue, seen, capture_only=True)
                        wp.save_seen(seen)
                elif is_ready:
                    if args.role=='watch':
                        holds=rt.publication_holds()
                        held_keys=[key for key in keys if holds.get(key,0)>time.time()]
                        active_keys=[key for key in keys if key not in held_keys]
                        if rt.config().get('candidate_capacity_precheck'):
                            import candidate_budget
                            active_keys=[key for key in active_keys if candidate_budget.admission(key)[0]]
                        if not decoupled and held_keys and time.time()-last_capture>60:
                            last_capture=time.time()
                            watch.sweep(held_keys,seen,100,bootstrap,vetting=False)
                            last_capture=time.time()
                        new,accepted=watch.sweep(active_keys,seen,5,bootstrap) if active_keys and not decoupled else (0,0)
                        if not decoupled:watch.save_seen(seen)
                        bootstrap=False
                        if new:watch.log(f'Codex detection: {new} new, {accepted} accepted')
                        if time.time()-last_pending_vet>(5 if decoupled else 60):
                            if decoupled:watch.recheck_pending_vet(active_keys,limit=8)
                            else:watch.recheck_pending_vet(active_keys)
                            last_pending_vet=time.time()
                        if time.time()-last_drain>600 and rt.room()[0]:
                            watch.recheck_deferred(active_keys)
                            watch.drain_queues(active_keys)
                            watch.promote_claims(active_keys)
                            last_drain=time.time()
                        # One repo at a time, every ~120s: reconciliation covers
                        # all active repos without a second queue-file writer.
                        if active_keys and time.time()-last_scan>120:
                            key=active_keys[scan_index%len(active_keys)];scan_index+=1
                            res=scan.scan_repo(key,30,15)
                            if not res.get('partial'):
                                (scan.QUEUE/f'{key}.json').write_text(json.dumps(res,indent=2)+'\n')
                                if res.get('candidates'):last_drain=0
                            else:
                                # Keep the prior queue intact. Re-read successful
                                # discoveries independently before dispatch.
                                for item in res.get('candidates',[]):
                                    watch.retain_for_vetting(key,{'number':item['number'],'createdAt':item['created_at']})
                                watch.log(f'{key}: partial scan, preserving existing queue')
                            last_scan=time.time()
                    else:
                        n=wp.one_pass(seen)
                        wp.save_seen(seen)
                        wp.log(f'Codex PR check completed: {n} queued')
            except rt.Paused as e:
                print('Paused:',str(e),flush=True)
                # Persist accepted event IDs even if the next judgement hit its cap.
                if args.role=='prwatch':wp.save_seen(seen)
            except Exception as e:
                import traceback
                traceback.print_exc()
                rt.setmeta(args.role+'_error',{'at':time.time(),'error':str(e)[:500]})
            if args.once:return
            time.sleep(5 if args.role=='watch' else 300)

if __name__=='__main__':
    signal.signal(signal.SIGTERM,lambda s,f:exit(0))
    main()
