"""Fail open to the existing display owner, except during actual system shutdown."""
import subprocess
p=subprocess.run(['systemctl','is-system-running'],capture_output=True,text=True,timeout=3)
if p.stdout.strip() not in ('stopping','offline'):
    subprocess.run(['systemctl','reset-failed','dlt-system-console.service'],timeout=3,check=False)
    subprocess.run(['systemctl','start','--no-block','dlt-system-console.service'],timeout=4,check=False)
