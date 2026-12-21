"""One read-only Pi discovery pass per live runner, even before PR approval."""
import json
import subprocess
import time

PI = 'earendil-works/pi'
OMNIGENT = 'omnigent-ai/omnigent'
LOGIN = 'chelsealong'
QUERY = '''query {
  viewer {login}
  repository(owner:"earendil-works", name:"pi") {
    object(expression:"HEAD:.github/APPROVED_CONTRIBUTORS") {
      ... on Blob {text isTruncated}
    }
    issues(first:30, states:OPEN, orderBy:{field:CREATED_AT,direction:DESC}) {
      nodes {number assignees {totalCount}}
    }
  }
}'''


def pi_approved(text):
    """Mirror pr-gate.yml: two fields, last valid capability wins."""
    capability = None
    for line in text.splitlines():
        fields = line.lower().split()
        if len(fields) == 2 and fields[0] == LOGIN and fields[1] in ('issue', 'pr'):
            capability = fields[1]
    return capability == 'pr'


def pi_revalidated(repo):
    """A startup grant is necessary but can expire before a model turn or write."""
    if (repo or '').lower() not in ('pi', PI):
        return True
    import runtime as rt
    return rt.config().get('pi_pr_access') is True and pi_snapshot()['access'] == 'pr'


def require_write(repo):
    if not pi_revalidated(repo):
        import runtime as rt
        raise rt.Paused('Pi PR access could not be reverified at publication')


def pi_snapshot():
    snapshot = dict(at=time.time(), access='unknown', issues=[], unassigned=[])
    try:
        result = subprocess.run(['gh','api','graphql','-f','query='+QUERY],
                                check=True, capture_output=True, text=True, timeout=25)
        response = json.loads(result.stdout)
        data = response['data']
        if response.get('errors') or data['viewer']['login'].lower() != LOGIN:
            return snapshot
        repo = data['repository']
        nodes = repo['issues']['nodes']
        snapshot['issues'] = [n['number'] for n in nodes]
        snapshot['unassigned'] = [n['number'] for n in nodes if n['assignees']['totalCount'] == 0]
        blob = repo['object']
        if blob['isTruncated'] is False and isinstance(blob['text'], str):
            snapshot['access'] = 'pr' if pi_approved(blob['text']) else 'read_only'
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        pass  # No grant on missing data or transport failures. Retry on next rotation.
    return snapshot


def initialize_pi():
    import runtime as rt
    snapshot = pi_snapshot()
    config = json.loads(rt.CONFIG.read_text())
    config['pi_pr_access'] = snapshot['access'] == 'pr'
    rt.CONFIG.write_text(json.dumps(config)+'\n')
    rt.setmeta('pi_discovery', snapshot)
    print(f"Pi discovery access={snapshot['access']} recent={len(snapshot['issues'])} "
          f"unassigned={len(snapshot['unassigned'])}", flush=True)
