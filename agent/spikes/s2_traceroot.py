"""Spike S2: one hello trace with a nested 'guard' span into traceroot."""
try:
    import _env
except Exception: pass
import traceroot
from traceroot import observe
traceroot.initialize()
@observe(name="guard.budget_check", metadata={"spike": "S2"})
def budget_check(price, cap):
    return {"price": price, "cap": cap, "verdict": "allow" if price <= cap else "block"}
@observe(name="never_forget.hello_run", tags=["spike"])
def run():
    return [budget_check(32.0, 75.0), budget_check(81.0, 75.0)]
print(run())
traceroot.flush(); traceroot.shutdown()
print("S2 sent; check app.traceroot.ai project my-llm-project for 'never_forget.hello_run'")
