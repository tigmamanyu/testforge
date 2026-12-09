"""Human-in-the-loop approval for guardrail overrides (HITL add-on module).

The safety layer decides *whether* an action is dangerous; this module decides
*whether a human said yes*. It is deliberately free of ``rich``, Typer and
Playwright so the decision logic can be unit-tested with a scripted approver and
so the console can change without touching the rule that keeps a run safe.

Three properties matter more than the prompt itself:

* **Fail closed.** Without an approver the action is refused, exactly as before
  this module existed. A missing TTY, end-of-input, an approver exception or an
  unknown answer all become a denial, never an approval.
* **The model cannot approve anything.** An approval only ever comes from an
  :class:`Approver` implementation or from ``--approve`` on the command line.
  Nothing here reads tool arguments, story text, generated cases or model
  output to decide.
* **No secret leaves the safety layer.** :class:`~webtest_agent.safety.guardrails.Guardrails`
  redacts the request before calling an approver, so even a custom UI cannot
  print a credential by accident.

The ledger also carries the audit trail: every decision becomes one
:class:`~webtest_agent.models.ApprovalRecord` (``steps.jsonl``) which the harness
mirrors as an ``agentest.approval`` span with the attribute names agentest
documented.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Final, Protocol, runtime_checkable

from webtest_agent.models import (
    ApprovalRecord,
    ApprovalScope,
    ApprovalSource,
    utcnow,
)

# Versioned policy identifier recorded on every decision (agentest T3-006).
# Bump it when the gate semantics change so old and new traces stay comparable.
APPROVAL_POLICY_VERSION: Final = "webtest-agent.guardrails.action-gate/1"

PROMPT_APPROVER: Final = "human:cli"
PREAPPROVAL_APPROVER: Final = "human:cli-flag"
NON_INTERACTIVE_APPROVER: Final = "system:non-interactive"


class RunAbortedError(RuntimeError):
    """The human asked to abort the whole run at an approval prompt.

    It is intentionally not a :class:`~webtest_agent.safety.guardrails.GuardrailViolation`:
    a refusal is fed back to the model, an abort must escape the agent loop and
    stop the harness.
    """


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """A redacted description of the blocked call shown to the approver.

    ``arguments`` and ``summary`` are already redacted by the time an approver
    sees them; the raw values never leave the guardrail.
    """

    case_id: str
    step: int
    tool: str
    label: str
    summary: str
    arguments: dict[str, Any]
    matched_text: str


@dataclass(frozen=True, slots=True)
class ApprovalDecision:
    """What an approver decided.

    ``granted`` with ``scope=None`` means "this one call". A denial must not
    carry a scope; the ledger rejects that combination.
    """

    granted: bool
    scope: ApprovalScope | None = None
    approver: str = ""
    reason: str = ""
    source: ApprovalSource = ApprovalSource.PROMPT


@runtime_checkable
class Approver(Protocol):
    """The one method the guardrail needs from a UI."""

    def decide(self, request: ApprovalRequest) -> ApprovalDecision: ...


class DenyingApprover:
    """An approver that never approves.

    Used for ``--non-interactive`` runs, CI and tests: the blocked action is
    refused with a structured reason instead of prompting.
    """

    def __init__(
        self,
        reason: str = "no interactive terminal; guardrail overrides are denied",
    ) -> None:
        self.reason = reason

    def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(
            granted=False,
            approver=NON_INTERACTIVE_APPROVER,
            reason=self.reason,
            source=ApprovalSource.NON_INTERACTIVE,
        )


class ApprovalLedger:
    """Run-, case- and call-scoped approvals plus the decision audit trail.

    One ledger lives for one run. The harness calls :meth:`begin_case` before
    each case and :meth:`begin_attempt` before each attempt, which is what makes
    "approve for this test case" expire where it should while a run-scoped
    approval survives.
    """

    def __init__(
        self,
        *,
        approver: Approver | None = None,
        approvals: Iterable[str] = (),
        policy_version: str = APPROVAL_POLICY_VERSION,
        on_record: Callable[[ApprovalRecord], None] | None = None,
    ) -> None:
        self.approver = approver
        self.policy_version = policy_version
        self.on_record = on_record
        self._preapproved: set[str] = {
            label.strip().lower() for label in approvals if label.strip()
        }
        self._run_approvals: set[str] = set()
        self._case_approvals: set[str] = set()
        # A granted "once" decision is remembered per (step, label) so the
        # second guard path for the same call does not prompt a second time.
        self._once: dict[tuple[int, str], bool] = {}
        self._case_id: str = ""
        self._records: list[ApprovalRecord] = []

    # -- lifecycle ---------------------------------------------------------

    @property
    def case_id(self) -> str:
        return self._case_id

    @property
    def preapproved(self) -> frozenset[str]:
        return frozenset(self._preapproved)

    @property
    def records(self) -> tuple[ApprovalRecord, ...]:
        return tuple(self._records)

    def begin_case(self, case_id: str) -> None:
        """Start a case: case-scoped approvals and one-shot grants expire."""
        self._case_id = case_id
        self._case_approvals.clear()
        self._once.clear()

    def begin_attempt(self) -> None:
        """Start an attempt: a one-shot grant never survives a retry."""
        self._once.clear()

    # -- queries -----------------------------------------------------------

    def approved(self, label: str) -> bool:
        """True when the category was already approved for this run or case."""
        cleaned = label.strip().lower()
        return cleaned in self._run_approvals or cleaned in self._case_approvals

    def take_once(self, step: int, label: str) -> bool:
        """Consume a one-shot grant for ``(step, label)``.

        The second guard path for one tool call calls this and skips the
        prompt; the grant is removed so a later step asks again.
        """
        return self._once.pop((step, label.strip().lower()), False)

    # -- decision ----------------------------------------------------------

    def decide(self, request: ApprovalRequest) -> ApprovalRecord | None:
        """Ask the approver, apply the scope and record exactly one decision.

        Returns ``None`` when the category was already approved (the caller
        should allow the call without recording a duplicate request).

        :class:`RunAbortedError` is recorded as a denial and then re-raised, so
        the audit trail keeps the reason even though the run stops.
        """
        label = request.label.strip().lower()
        if self.approved(label):
            return None

        if label in self._preapproved:
            decision = ApprovalDecision(
                granted=True,
                scope=ApprovalScope.RUN,
                approver=PREAPPROVAL_APPROVER,
                reason=f"pre-approved by --approve {label}",
                source=ApprovalSource.PREAPPROVAL,
            )
        elif self.approver is None:
            decision = ApprovalDecision(
                granted=False,
                approver="system:no-approver",
                reason="no approval channel is configured; the action is refused",
                source=ApprovalSource.NON_INTERACTIVE,
            )
        else:
            try:
                decision = self.approver.decide(request)
            except RunAbortedError:
                self._emit(
                    self._record(
                        request,
                        ApprovalDecision(
                            granted=False,
                            approver=PROMPT_APPROVER,
                            reason="the run was aborted by the human operator",
                            source=ApprovalSource.PROMPT,
                        ),
                    )
                )
                raise
            except Exception as error:  # a broken prompt is a denial, never an approval
                record = self._record(
                    request,
                    ApprovalDecision(
                        granted=False,
                        approver=PROMPT_APPROVER,
                        reason=(
                            "the approval prompt failed "
                            f"({type(error).__name__}); the action is denied"
                        ),
                        source=ApprovalSource.PROMPT,
                    ),
                )
                self._emit(record)
                return record

        return self._apply(request, decision)

    # -- internals ---------------------------------------------------------

    def _apply(
        self, request: ApprovalRequest, decision: ApprovalDecision
    ) -> ApprovalRecord:
        label = request.label.strip().lower()
        granted = bool(decision.granted)
        scope = decision.scope if granted else None
        if granted and scope is None:
            # An approver that only says "yes" approves this call, never more.
            scope = ApprovalScope.ONCE
        if scope is ApprovalScope.ONCE:
            self._once[(request.step, label)] = True
        elif scope is ApprovalScope.CASE:
            self._case_approvals.add(label)
        elif scope is ApprovalScope.RUN:
            self._run_approvals.add(label)

        record = self._record(
            request,
            ApprovalDecision(
                granted=granted,
                scope=scope,
                approver=decision.approver,
                reason=decision.reason,
                source=decision.source,
            ),
        )
        self._emit(record)
        return record

    def _record(
        self, request: ApprovalRequest, decision: ApprovalDecision
    ) -> ApprovalRecord:
        return ApprovalRecord(
            case_id=request.case_id or self._case_id,
            step=request.step,
            tool=request.tool,
            label=request.label,
            granted=decision.granted,
            scope=decision.scope,
            approver=decision.approver,
            reason=decision.reason,
            source=decision.source,
            policy_version=self.policy_version,
            target=request.matched_text,
            timestamp=utcnow(),
        )

    def _emit(self, record: ApprovalRecord) -> None:
        self._records.append(record)
        if self.on_record is None:
            return
        try:
            self.on_record(record)
        except Exception:  # an audit listener must not break a run
            pass
