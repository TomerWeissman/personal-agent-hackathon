# evals

Our own before/after evals for Never Forget. Fixed cases, a written definition of success, results per run in `results/`.
Public and held-out splits are reported separately; the held-out split was never looked at while writing v2.

## Eval 1: trigger parsing (`evals/trigger_parsing/`)

Does the agent notice a friend's birthday in a Telegram message, and get **who**, **when** and **how late** right?

- **Dataset**: 40 hand-written, labelled messages with chat context (sender, DM or group, participants), "today" fixed at Sun 2026-12-13.
  `dataset.jsonl` = 30 public, `dataset_holdout.jsonl` = 10 held out. 23 are triggers, 17 are not.
  Covers: birthday today, belated (1-7 days), too late (14 days), upcoming (tomorrow, next Saturday, "el 20"), a friend's own birthday,
  other people's birthdays in group chats, the user's own birthday ("Happy birthday bro!" in a DM), relatives of the sender (my sister, my mom),
  noise (party planning, a company's 10th birthday, a car's "birthday", gift questions), sarcasm, a self-correction ("oh wait, it's next week"),
  Hebrew, Russian, Spanish, French, typos ("hapy bday maiaa!!1"), abbreviations (HBD), emoji-only ("🎂🎉 Artem!!", "🎈🎈🎈 @lior_k").
- **Trigger definition**: the birthday person is the sender or another named friend in the chat, and the birthday was 0-7 days ago.
- **Metrics**: `trigger` = is_trigger accuracy over all cases; `who`, `when` (exact birthday date), `days late` = accuracy on the true triggers;
  `all` = case fully correct (trigger right, and if a trigger, who + date + days late right).
- **Tracing**: each case is a traceroot span `eval.trigger_case` (input, prediction, gold, pass, failed fields, category) under one
  `eval.trigger_parsing` trace per run, tagged with the version, so failures can be filtered in traceroot (app.traceroot.ai).

### Results (gpt-4.1-mini, temperature 0)

| Version | Split | n | Trigger | Who | When | Days late | **Fully correct** | Trigger P / R |
|---|---|---:|---:|---:|---:|---:|---:|---|
| v1 baseline | public | 30 | 66.7% | 55.6% | 61.1% | 61.1% | **56.7%** | 0.75 / 0.67 |
| v1 baseline | held-out | 10 | 80.0% | 60.0% | 60.0% | 60.0% | **80.0%** | 1.00 / 0.60 |
| v2 | public | 30 | 100% | 100% | 94.4% | 94.4% | **96.7%** | 1.00 / 1.00 |
| v2 | held-out | 10 | 90.0% | 80.0% | 80.0% | 80.0% | **90.0%** | 1.00 / 0.80 |
| live `nf.parse` (WS2, 12:42 PT) | public | 30 | 86.7% | 100% | 88.9% | 88.9% | **80.0%** | 0.82 / 1.00 |
| live `nf.parse` (WS2, 12:42 PT) | held-out | 10 | 60.0% | 80.0% | 40.0% | 40.0% | **40.0%** | 0.57 / 0.80 |

v2 was re-run once (`results/v2_rerun.json`): identical scores. Cost: v1 about 5k tokens, v2 about 30k tokens per full run (under $0.02).

### v1 failure analysis (public split, 13 failures)

v1 = one naive prompt: "is this a birthday trigger? return friend, date, days late", the message text only.

| Class | Cases | What went wrong |
|---|---|---|
| A. No chat context | t02, t07 | "it's my birthday today": friend returned as "unknown" or "Tomer", because v1 never sees the sender. |
| B. Upcoming fired | t04, t17, t23 | "turns 30 tomorrow", "next Saturday", "cumple años el 20" were flagged as triggers. |
| C. Too late fired | t20 | "two weeks ago" flagged (14 days late; we only act 0-7 days late). |
| D. Other languages missed | t08, t24 | Hebrew "יום הולדת שמח נועה", Russian belated "с прошедшим" not recognised. (Spanish and French were fine.) |
| E. Short forms missed | t13, t22, t25 | Emoji-only "🎂🎉 Artem!!", "HBD Noa", "today's my bday!!" missed. |
| F. Sarcasm | t29 | "happy birthday to me 🙃 locked out of my apartment" dismissed as a joke; it is still her birthday. |
| G. Date not resolved | t12 | Typo greeting detected but no date or days late returned. |
| H. Name not canonical | t12 | "maiaa" instead of the participant "Maya". |

### v2 changes (`parser_v2.py`, each maps to a class)

1. Chat context in the prompt: sender, chat type and title, participants, the user's name (A).
2. The model only extracts `person`, `person_kind` (sender / participant / user / other) and the birthday date. **Code** computes
   days late and decides: trigger only if kind is sender or participant and 0 <= days late <= 7 (B, C).
3. The prompt lists multilingual greetings and belated markers, HBD/bday, typos, emoji-only greetings, sarcasm that still states a birthday,
   and what is noise (relatives of the sender, companies, objects, parties, the user's own birthday) (D, E, F).
4. A dated calendar of recent days in the prompt so "Thursday", "yesterday", "a week ago" resolve (G).
5. Name canonicalised to a chat participant in code (typos, other scripts, @handles) (H).

### Remaining failures (for v3)

- t27 (public): Hebrew "מצטערת שפספסתי אתמול" ("sorry I missed it yesterday") resolved to 2 days late instead of 1.
- h01 (held-out): French "c'était mercredi non?" (past tense) resolved to the coming Wednesday, so not a trigger.
  Fix: a calendar of past days only, plus the rule "belated or past tense means a date on or before today".
  Not applied to v2, so the held-out number stays honest.

These rules are handed to WS2 for the live parser (`agent/nf/parse.py`), scored with `--parser adapter_ws2`
(fake chat list from the case's participants, fixed date; no private data or Telegram). The live parser was written
in parallel without v2's rules. Its misses: weekday words resolved wrong (no calendar in the prompt: "el martes" = 11 days late),
relatives, companies and the user fire as friends ("Sister", "Mom", "Acme", "Bro"; it relies on the bot asking Tomer when no chat matches),
"🎈 @lior_k" missed. "Tomorrow" counting as a trigger is a deliberate product choice there (up to 2 days early), but our label says no.

## Eval 2: gift grounding (`evals/grounding/`)

Every gift option must rest on a real chat line. For each demo friend's evidence (private, `~/hack-settings/evidence/`; the repo keeps
numbers only, friends anonymised as F1-F4), over all extracted quotes:
**verbatim** = the quote appears character-for-character in the cited message (the extractor's code check), **own words** = sent by the
friend, not by Tomer, **>= 4 words**, and **grounded** = all three.

| Extractor | Quotes | Verbatim | Friend's own words | >= 4 words | **Grounded (all 3)** | Friends with >= 3 grounded |
|---|---:|---:|---:|---:|---:|---:|
| v1 (`nf/evidence.py`, first version) | 20 | 85% | 85% | 75% | **55%** | 3 / 4 |
| v2 (WS2: own words, >= 4 words, context, verbatim check) | 20 | 90% | 100% | 75% | **65%** | 3 / 4 |

Findings: both non-verbatim v2 quotes are long (41 and 58 words); on quotes of 25 words or fewer, verbatim is 94%. One friend has 3 of 5
quotes under 4 words in both versions. v2 now flags every check per quote (`verified`), so the agent only shows grounded quotes;
next step for WS2: cap quotes at about 25 words and retry once when the verbatim check fails.

## Commands

```bash
cd ~/hack/repo
~/hack/.venv/bin/python evals/trigger_parsing/run.py --parser baseline_v1 --tag v1
~/hack/.venv/bin/python evals/trigger_parsing/run.py --parser parser_v2  --tag v2
~/hack/.venv/bin/python evals/trigger_parsing/run.py --parser adapter_ws2 --tag ws2  # live agent/nf/parse.py
~/hack/.venv/bin/python evals/grounding/run.py --anon
python3 bench/selftest.py   # new bench task: oracle passes, every trap fails the right check
```
