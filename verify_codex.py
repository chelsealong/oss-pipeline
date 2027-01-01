#!/usr/bin/env python3
"""Offline commit gate for the active Codex runtime; never invokes model APIs."""
import ast
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import yaml

root=Path(__file__).resolve().parent
for path in root.glob('*.py'):
    ast.parse(path.read_text(),filename=str(path))
for path in root.glob('*.sh'):
    subprocess.run(['bash','-n',str(path)],check=True)
for path in (root/'.github/workflows').glob('*.yml'):
    yaml.safe_load(path.read_text())
# Git hooks export the parent index/worktree into every test subprocess. Strip
# these so temporary fixture repositories cannot accidentally stage the parent.
test_env={key:value for key,value in os.environ.items() if not key.startswith('GIT_')}
def runtime_database():
    return {path.name:hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (root/'.runtime').glob('queue.sqlite3*') if path.is_file()}
before=runtime_database()
try:
    subprocess.run([sys.executable,'-m','unittest','-v','test_runtime','test_recovery','test_task_lessons','test_codex_host','test_resumption','test_pr_followup','test_claim_admission','test_discovery_recovery','test_publication_holds','test_production_reliability','test_model_budget','test_repo_limits','test_screening','test_screenshot_evidence','test_november_recovery','test_creation_recovery','test_candidate_budget','test_competing_pr','test_oc_parallel','test_oc_validation','test_coordination','test_adk_validation','test_assignment_safety','test_watch_takeover','test_omnigent_refresh','test_omnigent_automation','test_intake_recovery'],cwd=root,env=test_env,check=True)
finally:
    if runtime_database()!=before:
        raise RuntimeError('Offline tests modified the real runtime database; fix fixture isolation before deployment')
print('Codex gate passed: Python/shell syntax, archived workflow YAML, runtime regression tests; no API calls.')
