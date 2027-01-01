"""Bounded read-only lookups during fresh fixes. Never grants publication rights."""
import json
import os
import subprocess
import threading
import tempfile

REPOS = {'openclaw': 'openclaw/openclaw', 'adk': 'google/adk-python'}
INTERVAL = 120
CONFIRM_AFTER = 20
QUERY = """query($owner:String!, $name:String!, $number:Int!) {
  repository(owner:$owner, name:$name) {
    issue(number:$number) {
      number
      closedByPullRequestsReferences(first:20,includeClosedPrs:true) {
        nodes {number state author{login} repository{nameWithOwner}}
      }
    }
  }
}"""


class Superseded(Exception):
    """Only emitted once the matching Codex turn has stopped."""


def target(task, phase):
    if (not task or phase != 'generation' or task.get('kind') != 'fix'
            or task.get('attempts') != 1 or task.get('repo') not in REPOS):
        return None
    return [task['repo'], task['number']]


def lookup(key, number):
    # The host owns the query. No checkout, model-supplied command or external
    # text is used. Standard job token only, with an absolute GitHub host.
    token = os.environ.get('OSS_READONLY_GH_TOKEN')
    if not token:
        return set()
    repo = REPOS[key]
    owner, name = repo.split('/')
    with tempfile.TemporaryDirectory(prefix='oss-issue-read-') as isolated:
        result = subprocess.run(
            ['gh', 'api', '--hostname', 'github.com', 'graphql', '-f', 'query='+QUERY,
             '-f', 'owner='+owner, '-f', 'name='+name, '-F', f'number={number}'],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=True, cwd=isolated,
            env={'PATH':os.environ['PATH'], 'GH_TOKEN':token, 'GH_PROMPT_DISABLED':'1',
                 'HOME':isolated, 'GH_CONFIG_DIR':isolated})
    payload = json.loads(result.stdout)
    if payload.get('errors'):
        return set()
    issue = payload['data']['repository']['issue']
    if issue['number'] != number:
        return set()
    hits = set()
    for pr in issue['closedByPullRequestsReferences']['nodes']:
        login = (pr.get('author') or {}).get('login')
        if (pr.get('state') in ('OPEN','MERGED') and pr['repository']['nameWithOwner'] == repo
                and login and login.lower() != 'chelsealong'
                and type(pr.get('number')) is int and pr['number'] > 0):
            hits.add(pr['number'])
    return hits


def start(request, stream, stop):
    scope = request.get('competition')
    if (not scope or request.get('phase') != 'generation' or request.get('read_only')
            or request.get('probe') or not isinstance(scope,list) or len(scope)!=2
            or scope[0] not in REPOS or type(scope[1]) is not int or scope[1]<=0):
        return
    key, number = scope

    def watch():
        prior = set()
        while not stop.wait(CONFIRM_AFTER if prior else INTERVAL):
            try:
                current = lookup(key, number)
            except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
                # Unknown or transient failure: continue with standard final checks.
                current = set()
            confirmed = current & prior
            if confirmed and not stop.is_set():
                stream.put(Superseded(f"Competing PR #{min(confirmed)} confirmed twice for {REPOS[key]}#{number}"))
                return
            prior = current

    threading.Thread(target=watch, daemon=True).start()
