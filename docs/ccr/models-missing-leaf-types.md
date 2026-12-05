# CCR — S5 (models): three contract gaps found while building the compilers and adapter

Filed per `docs/08 §1`. **S5 has not edited `src/pfs_contracts/`.** Each item below is working
around the gap locally so nothing is blocked on a negotiation; each names the local workaround
that should be deleted when the contract lands.

**Status:** **RESOLVED** by S1 (ae66881) — all three items landed: stem-derived `BANNED_VERBS` + `SANCTIONED_NEGATIONS`, `ModelPayload` + `PromptCompiler` (attachments as PATHS, docs/02 §7 amended), and `domain/errors.py`. Every local workaround named below can be deleted.

Requested by: S5 · Model Adapters, Compilers & Router.
Affects: S1 (owner), plus every section listed per item.

---

## CCR-M-01 — `ModelPayload` and `PromptCompiler` are in the §7 inventory but not in the code

**What's wrong.** `docs/02 §4` declares `PromptCompiler.compile(spec, ctx) -> ModelPayload`, and
`docs/02 §7` lists `ModelPayload` as a value object S1 must define ("the exact provider request
body + the prompt text, retained verbatim for the ledger"). Neither name exists anywhere in
`src/pfs_contracts/` — checked with
`grep -rn "ModelPayload\|PromptCompiler" src/` (only hits are in `docs/`). This makes
**AC-C-02** ("every leaf type in the `02 §7` inventory is defined") currently false.

**Who else is affected.** S12 (the Prompt Ledger writes this type), S6 (the generation worker
compiles then submits), S7 (QC joins outcomes back to the prompt that produced them). Three
sections inventing three shapes for the ledger row is exactly the failure `§1` exists to
prevent.

**Minimal change.** Add `ModelPayload` to `contracts/domain/values.py` — additive, nothing
breaks. Suggested shape, which is what `pfs_models/payload.py` implements today:

```python
class ModelPayload(Frozen):
    model_id: str
    mode: GenMode
    prompt: str
    body: dict[str, Any]        # provider request body, attachments as PATHS (see note)
    resolution: str
    duration_s: int
    attachments: tuple[Path, ...] = ()
    asserted_clauses: tuple[str, ...] = ()
    # prompt_sha256 / body_sha256 as properties
```

**One decision that needs S1's ruling, not just a copy-paste.** `§7` says "the *exact* provider
request body". Taken literally that means the base64 data URIs as transmitted, which is ~5 MB
per 2K anchor and ~10 MB per keyframe generation. Storing that per generation makes the Prompt
Ledger — whose entire value is being queryable (`docs/07 §5`) — unusable. `pfs_models` therefore
stores the body with attachments as filesystem paths and substitutes data URIs at submit time;
the body is exactly reproducible from paths + prompt. **Recommend S1 adopt the paths form and
amend the `§7` wording**, because the literal reading is a decision nobody would make twice.

**Local workaround in place:** `src/pfs_models/payload.py`. Delete on landing.

---

## CCR-M-02 — `BANNED_VERBS` misses bare infinitives, and an accepted clip proves it

**What's wrong.** `validation/banned_verbs.py` holds inflected forms (`answers`, `answering`,
`talking`) but not the bare infinitive after "turns to". So this passes the V6 gate:

> "a woman turns to answer someone behind her"

That line is **not hypothetical and not from a rejected clip** — it is in the prompt for clip
11b, one of the 23 *accepted* clips (playbook G6). The same prompt ends "while everyone keeps
talking and moving". Both fabricate speech; both shipped, because nothing was checking. Rule 2
is a platform invariant (`CLAUDE.md` §3, `domain/policy.py::PlatformInvariants`), so the
correct behaviour is to reject them — which means the fixture corpus contains an accepted clip
whose prompt our own gate refuses, and that is the right outcome, not a bug.

**Who else is affected.** S4 (V6 runs at Gate B on planner output), S7 (output verification),
S11 (invariant enforcement). Anyone relying on V6 currently has a hole the same shape.

**Minimal change.** Append to `BANNED_VERBS` — additive, no version bump:
`answer`, `speak`, `shout`, `reply`, `explain`, `ask`, `chat`, `call out to`, `mouthing`,
`mid-conversation`. Consider matching on a stem (`answer\w*`) rather than enumerating forms,
since the current list is one inflection away from a hole in every entry.

**A second, subtler point S1 should decide.** `find_banned_verb` necessarily matches the clauses
that *forbid* speech: `"Nobody speaks and no mouth forms words."` contains `speaks`, so running
V6 over a finished prompt fails on the sentence that makes the prompt safe. `pfs_models` strips
a fixed list of sanctioned negations before scanning (`prose.strip_sanctioned_negations`). That
logic belongs next to the verb list, not in one consumer, because S7 and S11 will hit it too.

**Local workaround in place:** `prose.LOCAL_BANNED_SPEECH`, `prose.find_speech`,
`prose.strip_sanctioned_negations`. Delete on landing.

---

## CCR-M-03 — `BalanceExhausted` is a production exception living in `fakes/`

**What's wrong.** `pfs_contracts.fakes.BalanceExhausted` is the named signal for HTTP 402
`insufficient_balance_error (1008)`, and the orchestrator must catch it to pause a job cleanly
mid-chain (`AC-M1-07`). The real adapter raises the same condition, so it now imports a
production exception from a module named `fakes`. That reads as a mistake at every call site
and invites someone to define a second, incompatible one.

**Who else is affected.** S6 (pause-on-402 is its behaviour), S9 (surfaces it to the user),
S12 (ledger row).

**Minimal change.** Move `BalanceExhausted` (and `FakeDownloadHang`'s real counterpart, if one
is wanted) into `contracts/domain/` — e.g. `domain/errors.py` — and re-export from `fakes` so
nothing breaks. Purely additive if the re-export stays.

**Local workaround in place:** `src/pfs_models/minimax/adapter.py` imports it from `fakes` and
raises it directly, so the type the orchestrator catches is already correct.

---

## Resolution (all three landed by S1)

Verified against the current contracts, not taken on trust:

| Item | Landed as | S5 local workaround |
|---|---|---|
| CCR-M-01 | `domain/values.py::ModelPayload` with `prompt_sha256`/`body_sha256`; `protocols.PromptCompiler`. Attachments are **paths**; `docs/02 §7` amended | `pfs_models/payload.py` **deleted** |
| CCR-M-02 | `SPEECH_STEMS` + `BANNED_PHRASES` derive `BANNED_VERBS`; `SANCTIONED_NEGATIONS` and `strip_sanctioned_negations` beside the verb list; `find_banned_verb(text, allow_negations=True)` | `prose.LOCAL_BANNED_SPEECH`, `prose.find_speech`, `prose.strip_sanctioned_negations` **deleted** |
| CCR-M-03 | `domain/errors.py::BalanceExhausted` and `DownloadStalled`, re-exported from `fakes` | adapter now imports from `domain.errors` |

Two notes carried forward, because they are easy to lose:

1. **The negation exemption is asymmetric on purpose.** A finished prompt is scanned with
   `allow_negations=True`; a single *action* is scanned strictly. A planner emitting "nobody
   speaks" as a person's action is a different bug, and exempting it would hide that bug.
2. **`prose.self_check` is retained** on top of the contract gate. It adds the freeze-phrase
   (F1) and blend-phrase (F3/F6) checks, which have no contract equivalent, and it runs on
   compiler *output* rather than on planner input — the last gate before a paid endpoint.

`ProviderContractError` stayed local (`pfs_models/errors.py`): it means the vendor's response
shape does not match our assumptions, which is an adapter's problem, not the pipeline's.

---

## CCR-M-04 — the error taxonomy has no kind for "outcome unknown, possibly charged"

Filed after mapping the MiniMax adapter onto `domain/errors` (commit c776953). Everything
mapped cleanly except one case, and it is the expensive one.

**What's wrong.** `FailureKind` has `API_ERROR · BALANCE · STALLED · DOWNLOAD · POLICY · QC ·
INVALID_PAYLOAD`, and `ProviderError.vendor_charged` is derived from `kind`. There is no member
for: *the provider accepted our request, then answered in a shape we cannot parse.* Concretely,
a submit that returns HTTP 200 with no `task_id` anywhere in the body. A generation may be
running and billable, or nothing may have happened — we cannot tell from the response.

Both available mappings are wrong in a way that costs money:

- `ProviderApiError` (`API_ERROR`) says nothing was generated and retrying is free. If a
  generation *did* start, the retry is a second billable attempt for one clip — the exact
  failure `errors.py` opens by warning about.
- `InvalidPayload` (`INVALID_PAYLOAD`, non-retryable) is safe on cost but untrue: the provider
  did not reject the request, so this hides a vendor-response bug behind a compiler-bug label
  and sends whoever debugs it to the wrong file.

`vendor_charged` returning a confident `False` is the specific hazard: it is the value the
billing engine reads, and here the honest answer is "unknown".

**Minimal change.** Either is additive:

1. Add `FailureKind.UNKNOWN_OUTCOME`, with `vendor_charged` raising or returning `None` for it
   and membership in `NON_RETRYABLE` (never resubmit on an unknown outcome — reconcile first).
2. Or add `may_have_been_charged: bool = False` to `ProviderError` and widen `vendor_charged`
   to `bool | None`.

Option 1 is preferable: it keeps callers branching on `.kind` as designed, and the reconcile
path is then discoverable from the enum rather than from a flag someone must know to read.

**Local workaround in place.** `pfs_models/errors.py::ProviderContractError` subclasses
`ProviderError` with `kind = API_ERROR` (so `except ProviderError` and `.kind` both work — S6
needs no new `except` clause), adds `may_have_been_charged`, and **overrides `vendor_charged`
to raise `NotImplementedError`** rather than answer `False`. Deliberately loud: a billing
engine that reads it gets a stack trace pointing here instead of a silent under-bill. This is
the one local error class I did not delete, and the reason is that deleting it means choosing
one of the two wrong mappings above. Tested in
`tests/models/test_adapter.py::test_a_missing_task_id_flags_that_the_outcome_is_unknown`.

**Also, a small request while `DownloadStalled` is being touched:** it would usefully carry
`bytes_received: int` and `attempts: int`. The resumable downloader has both, and they are what
tells an operator "dead from the start" from "was making progress" — the difference between a
config problem and a flaky link. They currently survive only in the message string, which S12
cannot aggregate. `pfs_models/minimax/download.py` interpolates them for now.
