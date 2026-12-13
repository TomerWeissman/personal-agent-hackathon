"""Copy a local script into the smol VM and run it there with chosen env keys injected (values never printed)."""
import os, subprocess, sys, base64, _env
machine, script, *keys = sys.argv[1:]
src = base64.b64encode(open(script, "rb").read()).decode()
envargs = []
for k in keys:
    if os.environ.get(k): envargs += ["-e", f"{k}={os.environ[k]}"]
    else: print(f"{k}: EMPTY locally"); 
cmd = ["smol", "cloud", "exec", "-n", machine, *envargs, "--", "sh", "-c",
       f"mkdir -p /app && echo {src} | base64 -d > /app/{os.path.basename(script)} && cd /app && touch _env.py && python3 {os.path.basename(script)}"]
r = subprocess.run(cmd, capture_output=True, text=True)
out = r.stdout + r.stderr
for k in keys:  # scrub just in case
    if os.environ.get(k): out = out.replace(os.environ[k], "<redacted>")
print(out[-4000:]); sys.exit(r.returncode)
