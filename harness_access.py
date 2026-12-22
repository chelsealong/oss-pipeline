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


# Omnigent intake labels contributor-friendly reports and assigns the triage
# maintainer in the same run. A human assignment is never inferred from a name.
OMNIGENT_INTAKE = """query Intake($n:Int!){
  repository(owner:"omnigent-ai",name:"omnigent"){
    object(expression:"HEAD:.github/MAINTAINER"){...on Blob{text isTruncated}}
    issue(number:$n){
      state author{login} assignees(first:2){totalCount nodes{login}}
      labels(first:50){totalCount nodes{name}}
      timelineItems(last:1,itemTypes:[ASSIGNED_EVENT,UNASSIGNED_EVENT]){
        nodes{__typename ...on AssignedEvent{
          actor{__typename login} assignee{...on User{login}}
        }}
      }
    }
  }
}"""


def omnigent_intake(issue, gh):
    """Verify a single automated triage owner each time, including before push."""
    import runtime as rt
    owners = issue.get('assignees') or []
    if not {'Bug', 'help wanted', 'triaged'} <= {x['name'] for x in issue.get('labels', [])}:
        return False
    if len(owners) != 1 or not owners[0].get('login'):
        return False
    owner = owners[0]['login'].lower()
    try:
        response = json.loads(gh(['api', 'graphql', '-f', 'query=' + OMNIGENT_INTAKE,
                                  '-F', 'n=' + str(issue['number'])]))
        if response.get('errors'):
            raise ValueError('partial GitHub result')
        repo = response['data']['repository']
        roster, live = repo['object'], repo['issue']
        if roster['isTruncated'] is not False or not roster['text']:
            raise ValueError('missing maintainer roster')
        maintainers = {line.strip().lower() for line in roster['text'].splitlines()}
        author = (live['author'] or {}).get('login', '').lower()
        if not author or author != (issue.get('user') or {}).get('login', '').lower():
            raise ValueError('issue author unavailable or changed')
        if (live['state'] != 'OPEN' or owner not in maintainers
                or author == owner
                or live['assignees']['totalCount'] != 1
                or live['assignees']['nodes'][0]['login'].lower() != owner):
            return False
        labels = live['labels']
        if (len(labels['nodes']) != labels['totalCount']
                or {x['name'] for x in labels['nodes']} != {x['name'] for x in issue['labels']}):
            raise ValueError('issue labels changed')
        events = live['timelineItems']['nodes']
        if not events or events[0]['__typename'] != 'AssignedEvent':
            return False
        event = events[0]
        return (event['actor'] == {'__typename': 'Bot', 'login': 'github-actions'}
                and event['assignee']['login'].lower() == owner)
    except (OSError, RuntimeError, ValueError, KeyError, IndexError, AttributeError,
            TypeError, subprocess.SubprocessError) as error:
        raise rt.JudgeDeferred('Omnigent intake not verified; retain for recheck') from error
