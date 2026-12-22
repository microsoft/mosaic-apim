# ADR 0036: Approving a request from its form answers

**Status:** Accepted

**Builds on:** [ADR 0027](0027-approvals-and-personal-notifications.md), whose approval policies this
extends, and [ADR 0014](0014-environments.md).

## Context

Administrators publish request forms, and each request keeps an immutable copy of the questions it
was asked and the answers given. Until now a person had to review every request that carried
answers, however simple. Administrators want to name the answers that are fine and let a policy
approve those requests.

Answers are the requester's own statements. They can be wrong, and a form changes over time, so an
option ID can come to mean something else.

## Decision

**A rule only narrows a policy.** `answerRule` is an optional extra condition on an approval policy.
Environment, scope, eligibility, production opt-in, waiting time and approval hours are still
required, and their blockers come first. A rule can't change who the requester is, their cost
center membership, the resource, or the limits, which still come only from the policy's grant
template. A policy without a rule still leaves every request with answers to a person.

**A rule reads structured answers only.** There are three checks, one for each question type:

| Question | Check | Accepts |
| --- | --- | --- |
| Single choice | `oneOf` | The chosen option is on the accepted list |
| Multiple choice | `onlyFrom` | At least one option is chosen, and every chosen option is on the list |
| Acknowledgment | `acknowledged` | The box was ticked |

Typed answers can't be checked, and an unchecked answer of any kind doesn't hold up an approval. The
policy editor says so. There's no "includes" check for multiple choice, because an accepted
option would hide an unaccepted one. An accepted acknowledgment is a statement, not proof that
someone is authorized or that their data is safe.

**A rule reads one form version.** It names a form revision, and the service stores that revision's
schema hash with the policy. A request matches only if its answers were recorded on that exact
version. A new rule has to name the active version. A saved rule can keep an older one, which still
applies to requests recorded on it. After a new form is published, requests sent on it wait for a
person until an administrator rechecks the policy.

**Anything unreadable goes to a person.** A request stays pending, with a reason, when it has no
answers, was recorded on another version, wasn't asked or didn't answer a checked question, has a
typed answer to one, or has a value that can't be read. A readable answer that isn't on the list
means the policy doesn't match, and the request stays pending as well.

**The write checks again.** The approval mutation and both repositories re-evaluate the rule against
the stored answers before they save a policy's decision. They also refuse a decision whose recorded
checks differ from the policy's current rule. They don't rely on the evaluator having done it.

**A decision records what it relied on.** Its provenance holds the policy's ID, name and revision,
the form revision and schema hash, and the checks. The answers aren't copied: they stay in the
request's snapshot. Request lists leave the checks out, and audit events record question IDs without
the accepted options, which could reveal an answer.

**A preview comes first.** The dry-run evaluates an unsaved policy against the waiting requests with
the same code and changes nothing. The console shows its result beside the on/off switch, and won't
turn a policy on until the preview has loaded.

AI recommendations stay advisory and still aren't given answers. No approval applies a gateway plan.

## Consequences

- Publishing a form, even to fix a typo, pauses answer-based approval of new requests until each
  policy is rechecked. The console carries over the checks whose question and options didn't change.
- MOSAIC keeps a policy's current revision only. The checks in a decision explain it after the
  policy changes or is deleted.
- An API or worker from before this change rejects a policy that has a rule rather than ignoring
  the rule. Deploy them together before saving the first one.

## Alternatives considered

- **Match a question across form versions when its text is unchanged.** It would keep policies
  running after unrelated edits. It also has to decide which edits change a question's meaning,
  including help text and neighboring questions. Naming one version needs no such judgment.
- **Match typed answers by keyword.** A requester could satisfy it by accident or on purpose.
- **Let answers choose the limits.** A self-reported answer would then set how much access someone
  gets.
