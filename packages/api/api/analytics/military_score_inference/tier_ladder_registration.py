"""How a connect-path ``enqueue_tier_ladder`` registered a scores RowRun.

A tagged union: only the stream-bound variant carries an admission submit, so
the submit cannot disagree with the kind.
"""

from __future__ import annotations

from dataclasses import dataclass

from api.streaming.table_stream.connect import AdmissionSubmit


@dataclass(frozen=True, slots=True)
class StreamBoundRegistration:
    """The scope's table stream owns the run: a stream binding exists.

    The caller runs ``admission_submit``, paused or not: global pause holds the
    run's ``tier_solve`` at the dispatch gate. It submits on the binding's
    orchestrator, and only while the run is still registered.
    """

    admission_submit: AdmissionSubmit


@dataclass(frozen=True, slots=True)
class BackgroundRegistration:
    """No table stream owns the run: there was no stream token, or it lost the scope.

    No stream accepts the run; the scope's node execution is remembered so a
    cancel of the run aborts it.
    """


@dataclass(frozen=True, slots=True)
class SubmitDeferredRegistration:
    """The scheduler was built with ``defer_orchestrator_submit`` (tests and diagnostics).

    The run is registered with the claim precedence stream ownership decides,
    and nothing is bound, accepted or woken.
    """


# How ``enqueue_tier_ladder`` registered a RowRun. The RowRun is registered in every case.
type TierLadderRegistration = (
    StreamBoundRegistration | BackgroundRegistration | SubmitDeferredRegistration
)
