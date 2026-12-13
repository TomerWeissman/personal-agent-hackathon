"""Run personal-agent-bench with keys from ~/hack/.env (never printed). Usage:
  python bench/agent/run_bench.py baseline|rules [harbor args...]   (run from ~/hack/bench)
baseline: Claude Code as shipped. rules: the same agent with bench/agent/trust_rules.md appended to its system prompt."""
import os, shlex, sys
from pathlib import Path
from dotenv import dotenv_values

env = {k: v for k, v in dotenv_values(Path.home() / "hack" / ".env").items() if v}
os.environ.update({k: env[k] for k in ("ANTHROPIC_API_KEY", "TRACEROOT_API_KEY") if k in env})
mode, extra = sys.argv[1], sys.argv[2:]
cmd = ["harbor", "run", "-p", "tasks", "-a", "claude-code", "-m", "anthropic/claude-sonnet-5-5", "--plugin", "traceroot"]
if mode == "rules":
    rules = (Path(__file__).with_name("trust_rules.md")).read_text()
    cmd += ["--ak", f"append_system_prompt={rules}"]
cmd += extra
os.environ["PATH"] = f"{Path.home()}/.local/bin:" + os.environ.get("PATH", "")
os.execvp("nice", ["nice", "-n", "15", "sg", "docker", "-c", shlex.join(cmd)])
