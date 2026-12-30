"""What a workflow step asks a person: questions, and the plan a creator step hands off.

A QUESTION from a ``user_input`` tool reaches Crew one of two ways, and the
way decides the shape of its answer (``PendingQuestion.via``):

- Over KAS's ``_kiro/userInput`` client request (:data:`VIA_USER_INPUT`), when
  the process was started with the ``userInput`` client capability (every KAS
  handshake declares it, ``acp.types.KAS_CLIENT_CAPABILITIES``). The request carries the whole question: each option's title,
  description, ``recommended`` flag and sub-option toggles, and a question with
  no options is a free-form one the person types an answer to
  (:func:`question_from_user_input`). The answer is TEXT
  (``{action: "answered", answer}``), with picked sub-options appended as
  ``"Title [a, b]"``. A question nobody answered is ``answered`` too, with
  main's text saying so (``acp.elicitation``): KAS reads every other reply,
  ``dismissed`` included, as "move on", which its tool tells the model is yes.
- Over KAS's legacy permission bridge (:data:`VIA_BRIDGE`, kiro-agent
  ``handleUserInputViaPermissionRequest``) on a process started without it: one
  question per ``session/request_permission``, its text as
  ``toolCall.title``, and one ``allow_once`` option per answer, labelled with
  the answer. A free-form question never reaches a client on that bridge: KAS
  moves the step on itself. Every tool approval KAS raises offers a reject
  option, a question never does, which is how the two are told apart
  (:func:`is_question_request`). The answer is the picked option id.

Either way a question is held for a person under EVERY approval mode: picking
an answer is not an allow, so no mode may pick one.
- A PLAN approval (``update_workflow``), whose ``_meta.kiro.workflowPlan`` is
  KAS's ``WorkflowPlanApproval``: the steps to add as a tree. Display data
  (:func:`plan_payload`).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Mapping

from kiro_crew.kas_workflows import wire

#: Option kinds that refuse. A request offering none of them is a question.
_REJECT_KINDS = frozenset({"reject_once", "reject_always"})

#: Longest question text and answer label kept.
_MAX_PROMPT_CHARS = 4000
_MAX_LABEL_CHARS = 500
#: Longest option / sub-option description, and longest typed answer sent back.
_MAX_DESCRIPTION_CHARS = 2000
_MAX_ANSWER_CHARS = 4000
#: Options and sub-options per option kept from a question.
_MAX_OPTIONS = 50
#: Longest option or question id kept. An id is echoed back whole, so a longer one
#: is dropped, never cut.
MAX_ID_CHARS = 256
_MAX_SUB_OPTIONS = 50

#: How a question reached Crew (``PendingQuestion.via``): KAS's legacy
#: permission bridge, or its ``_kiro/userInput`` client request.
VIA_BRIDGE = "bridge"
VIA_USER_INPUT = "user_input"
#: Plan nodes kept, and the longest string a plan node carries.
_MAX_PLAN_NODES = 400
_MAX_PLAN_STRING = 500

#: Characters a plan string is shown without: C0/C1 controls and the
#: bidirectional overrides and isolates that could make a tree read differently
#: from what is approved (KAS leaves neutralizing them to the client).
_BIDI = "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
#: U+2028 / U+2029 too: a log or reader that splits on them would see a new line.
_UNSAFE_RE = re.compile(f"[\u0000-\u001f\u007f-\u009f\u2028\u2029{_BIDI}]")
#: The same, for multi-line text: line breaks and tabs are kept.
_UNSAFE_TEXT_RE = re.compile(f"[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u2028\u2029{_BIDI}]")


def _safe(text: Any, limit: int = _MAX_PLAN_STRING) -> str | None:
    """*text* with control and bidirectional characters replaced, capped; None when empty."""
    value = wire.as_str(text)
    if value is None:
        return None
    cleaned = _UNSAFE_RE.sub(" ", unicodedata.normalize("NFC", value[: limit * 2]))
    return cleaned[:limit] or None


def _redact(text: str) -> str:
    from kiro_crew.platform import redact_via_context

    return redact_via_context(text)


# ── Questions ──


def is_question_request(params: Mapping[str, Any]) -> bool:
    """Whether a step's permission request is a ``user_input`` question.

    A question offers answers and nothing that refuses: every option is an
    ``allow_once`` named for an answer. A plan handoff and every tool approval
    offer a reject option, so neither matches; a request with no options is
    not a question either (nothing to pick).
    """
    options = [wire.as_mapping(o) for o in wire.as_list(params.get("options"))]
    if not options or any(o is None for o in options):
        return False
    kinds = {wire.as_str(o.get("kind")) for o in options if o is not None}
    return kinds == {"allow_once"} and not (kinds & _REJECT_KINDS)


@dataclass(frozen=True)
class SubOption:
    """One toggle shown under an option (``_kiro/userInput`` only); all start on."""

    label: str
    description: str | None = None
    #: The text sent back to KAS: the title as KAS sent it (``label`` is the
    #: redacted display copy). Empty means "same as label".
    answer: str = ""

    def to_payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"label": self.label}
        if self.description:
            out["description"] = self.description
        return out


@dataclass(frozen=True)
class QuestionOption:
    option_id: str
    label: str
    description: str | None = None
    recommended: bool = False
    sub_options_label: str | None = None
    sub_options: tuple[SubOption, ...] = ()
    #: The text sent back to KAS for this option (see :attr:`SubOption.answer`).
    answer: str = ""

    def to_payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"label": self.label}
        if self.description:
            out["description"] = self.description
        if self.recommended:
            out["recommended"] = True
        if self.sub_options:
            out["subOptions"] = [s.to_payload() for s in self.sub_options]
            if self.sub_options_label:
                out["subOptionsLabel"] = self.sub_options_label
        return out

    def compose(self, picked: tuple[SubOption, ...]) -> str:
        """KAS's answer text for this option with *picked* sub-options: ``"Title [a, b]"``."""
        title = self.answer or self.label
        if not picked:
            return title
        return f"{title} [{', '.join(s.answer or s.label for s in picked)}]"


@dataclass(frozen=True)
class PendingQuestion:
    """One step question waiting for a person's answer."""

    key: str
    request_id: int | str
    session_id: str
    workflow_id: str
    node_id: str
    question_id: str
    prompt: str
    options: tuple[QuestionOption, ...]
    created_at: float
    runtime: Any
    path: str | None = None
    slot: str | None = None
    #: :data:`VIA_BRIDGE` or :data:`VIA_USER_INPUT`: which request this answers,
    #: so which shape the answer takes (:meth:`result_for`).
    via: str = VIA_BRIDGE
    #: A step question's ``router_answers.AnswerClaim``: the only authority for answering it.
    claim: Any = field(default=None, compare=False, repr=False)

    @property
    def is_user_input(self) -> bool:
        return self.via == VIA_USER_INPUT

    @property
    def free_form(self) -> bool:
        """A ``_kiro/userInput`` question with no options: the person types the answer."""
        return self.is_user_input and not self.options

    def to_payload(self) -> dict[str, Any]:
        return {
            "key": self.key,
            # Empty for the chat's own question (no run, no step): null on the wire.
            "workflowId": self.workflow_id or None,
            "nodeId": self.node_id or None,
            "path": self.path,
            "slot": self.slot,
            "title": self.prompt,
            "createdAt": self.created_at,
            "questions": [
                {
                    "id": self.question_id,
                    "prompt": self.prompt,
                    "options": [o.to_payload() for o in self.options],
                    # KAS asks one question with one answer on both paths.
                    "multiSelect": False,
                    # Typed text only where KAS takes it: a free-form question.
                    "freeText": self.free_form,
                }
            ],
        }

    def _one_answer(self, answers: Mapping[str, Any]) -> Any:
        if set(answers) != {self.question_id}:
            raise ValueError("answer exactly the question this card asks")
        return answers[self.question_id]

    def option_for(self, answers: Mapping[str, Any]) -> str:
        """The option id the person's *answers* pick. Raises ValueError otherwise.

        One question with single-choice answers, so exactly one answer naming
        one offered option, by its label (or its option id).
        """
        raw = self._one_answer(answers)
        if isinstance(raw, list):
            if len(raw) != 1:
                raise ValueError("this question takes one answer")
            raw = raw[0]
        if not isinstance(raw, str) or not raw:
            raise ValueError("an answer must be one of the offered options")
        for option in self.options:
            if raw in (option.label, option.option_id):
                return option.option_id
        raise ValueError("that answer is not one of the offered options")

    def label_for(self, option_id: str) -> str | None:
        """The shown label of the offered option *option_id*, if it is one."""
        return next((o.label for o in self.options if o.option_id == option_id), None)

    def answer_text(self, answers: Mapping[str, Any]) -> str:
        """KAS's ``_kiro/userInput`` answer text for *answers*. Raises ValueError otherwise.

        - A free-form question takes the typed text (a string, or a one-element
          list), trimmed and non-empty.
        - Otherwise the answer names one offered option by its label: a plain
          string sends just the title; a list ``[label, *sub-option labels]``
          sends the title with the picked sub-options, in offered order, as
          ``"Title [a, b]"`` (KAS's own notation; an empty pick sends the title).
        """
        raw = self._one_answer(answers)
        if self.free_form:
            if isinstance(raw, list):
                if len(raw) != 1:
                    raise ValueError("this question takes one answer")
                raw = raw[0]
            text = raw.strip() if isinstance(raw, str) else ""
            if not text:
                raise ValueError("type an answer")
            if len(text) > _MAX_ANSWER_CHARS:
                raise ValueError(f"an answer is at most {_MAX_ANSWER_CHARS} characters")
            return text
        picked_subs: list[Any] = []
        if isinstance(raw, list):
            if not raw:
                raise ValueError("this question takes one answer")
            raw, picked_subs = raw[0], list(raw[1:])
        if not isinstance(raw, str) or not raw:
            raise ValueError("an answer must be one of the offered options")
        option = next((o for o in self.options if raw in (o.label, o.option_id)), None)
        if option is None:
            raise ValueError("that answer is not one of the offered options")
        if any(not isinstance(s, str) for s in picked_subs) or len(set(picked_subs)) != len(
            picked_subs
        ):
            raise ValueError("pick each sub-option at most once")
        offered = {s.label for s in option.sub_options}
        if not set(picked_subs) <= offered:
            raise ValueError("that sub-option is not offered for this answer")
        chosen = set(picked_subs)
        return option.compose(tuple(s for s in option.sub_options if s.label in chosen))

    def answer_value(self, answers: Mapping[str, Any]) -> str:
        """What the person's *answers* send back: an option id (bridge) or KAS's answer text.

        Raises ValueError when *answers* is not a valid answer to this question.
        """
        return self.answer_text(answers) if self.is_user_input else self.option_for(answers)

    def display_for(self, value: str) -> str:
        """The person-facing line for an :meth:`answer_value` result."""
        if self.is_user_input:
            return _shown(value, _MAX_ANSWER_CHARS) or ""
        return self.label_for(value) or value

    def default_answer(self) -> str | None:
        """What a bare "allow" on a surface that cannot show the options answers.

        A channel offers a question only Allow / Deny. Allow on the legacy bridge
        always took the first answer; here it takes the recommended option (else
        the first) with every sub-option on, KAS's own defaults. A free-form
        question has nothing to pick, so None: the caller dismisses it.
        """
        if not self.options:
            return None
        option = next((o for o in self.options if o.recommended), self.options[0])
        if not self.is_user_input:
            return option.option_id
        return option.compose(option.sub_options)

    def result_for(self, value: str) -> dict[str, Any]:
        """The JSON-RPC result answering this question's own request with *value*."""
        if self.is_user_input:
            return user_input_answered(value)
        return {"outcome": {"outcome": "selected", "optionId": value}}

    def answer_result(self, answers: Mapping[str, Any]) -> dict[str, Any]:
        """:meth:`result_for` the person's *answers*. Raises ValueError otherwise."""
        return self.result_for(self.answer_value(answers))

    def dismiss_result(self, *, person: bool = False) -> dict[str, Any]:
        """The JSON-RPC result that answers "no answer": KAS moves the step on.

        *person* is True when a person saw the question and dismissed it, so a
        ``_kiro/userInput`` answer says they declined rather than that nobody saw it.
        """
        if not self.is_user_input:
            return dict(_BRIDGE_CANCELLED)
        return user_input_no_answer(person=person)


#: The legacy bridge's "no answer" result.
_BRIDGE_CANCELLED: dict[str, Any] = {"outcome": {"outcome": "cancelled"}}


def user_input_no_answer(*, person: bool) -> dict[str, Any]:
    """The ``_kiro/userInput`` result for a question that got no answer.

    Always ``answered``, with text saying a person declined (*person*) or that no
    person saw it: KAS reads every other reply, ``dismissed`` included, as "move
    on", which its tool tells the model to take as yes. Built by the driver's own
    reply builder, so it is the reply every other KAS question gets.
    """
    from kiro_crew.agent_sdk.kas_workflows_driver import user_input_no_answer as _no_answer

    return _no_answer(person=person)


def user_input_answered(answer: str) -> dict[str, Any]:
    """The ``_kiro/userInput`` result carrying the person's *answer* text.

    A blank answer is no answer: it goes back as a person's decline, so KAS never
    gets an empty ``answer``.
    """
    if not (isinstance(answer, str) and answer.strip()):
        return user_input_no_answer(person=True)
    return {"action": "answered", "answer": answer}


def offers_a_tainted_answer(params: Mapping[str, Any], method: str) -> bool:
    """Whether a question of *method* offers an answer the display redaction would change.

    The person would then pick a text other than the one sent back as theirs, so the
    chat's own question path declines such a question unasked (``security.refuses``:
    a credential the redaction masks, or a flagged URL). Read on each option's title
    and sub-option titles on ``_kiro/userInput``, and each option's label on the
    permission bridge (:func:`_bridge_label`), within the caps the builders read. The question's text and the
    descriptions are not read: they are shown redacted.
    """
    from kiro_crew.agent_sdk.kas_workflows_driver import user_input_method
    from kiro_crew.security import refuses

    user_input = method == user_input_method()
    for raw in wire.as_list(params.get("options"))[:_MAX_OPTIONS]:
        item = wire.as_mapping(raw) or {}
        texts = [item.get("title") if user_input else _bridge_label(item)]
        if user_input:
            subs = wire.as_list(item.get("subOptions"))[:_MAX_SUB_OPTIONS]
            texts += [(wire.as_mapping(sub) or {}).get("title") for sub in subs]
        # The window ``_shown`` redacts a label from, so a secret its cap cuts is seen whole.
        if any(isinstance(t, str) and refuses(t[: _MAX_LABEL_CHARS * 4], _redact) for t in texts):
            return True
    return False


def dismiss_result_for(method: str) -> dict[str, Any]:
    """The "no answer" result for a request of *method*, before any question is built.

    Nobody saw such a request, so a ``_kiro/userInput`` one says no person could answer.
    """
    from kiro_crew.agent_sdk.kas_workflows_driver import user_input_method

    if method == user_input_method():
        return user_input_no_answer(person=False)
    return dict(_BRIDGE_CANCELLED)


def question_from_request(
    params: Mapping[str, Any],
    *,
    key: str,
    request_id: int | str,
    session_id: str,
    owner: tuple[str, str],
    created_at: float,
    runtime: Any,
    path: str | None,
    slot: str | None,
) -> PendingQuestion | None:
    """A held question for a question-shaped request, or None when it has no usable option.

    Options are deduplicated by id and by label: the person picks by label, so a
    second option shown like the first could not be told apart, and picking it would
    send the first's id.
    """
    tool_call = wire.as_mapping(params.get("toolCall")) or {}
    options: list[QuestionOption] = []
    seen: set[str] = set()
    labels: set[str] = set()
    for raw in wire.as_list(params.get("options"))[:_MAX_OPTIONS]:
        item = wire.as_mapping(raw) or {}
        option_id = _kept_id(item.get("optionId"))
        if option_id is None or option_id in seen:
            continue
        seen.add(option_id)
        label = _shown(_bridge_label(item), _MAX_LABEL_CHARS) or ""
        if not label or label in labels:
            continue
        labels.add(label)
        options.append(QuestionOption(option_id=option_id, label=label))
    if not options:
        return None
    prompt = _shown(tool_call.get("title"), _MAX_PROMPT_CHARS) or "The step has a question."
    return PendingQuestion(
        key=key,
        request_id=request_id,
        session_id=session_id,
        workflow_id=owner[0],
        node_id=owner[1],
        question_id=_kept_id(tool_call.get("toolCallId")) or "question",
        prompt=prompt[:_MAX_PROMPT_CHARS],
        options=tuple(options),
        created_at=created_at,
        runtime=runtime,
        path=path,
        slot=slot,
    )


def _bridge_label(item: Mapping[str, Any]) -> str | None:
    """What a permission bridge option is shown as: its name, or its id when it has none.

    Read by the screen (:func:`offers_a_tainted_answer`) and by the card, so the text
    screened is the text shown.
    """
    return wire.as_str(item.get("name")) or wire.as_str(item.get("optionId"))


def _kept_id(value: Any) -> str | None:
    """*value* as an id kept whole, or None when it is not one or is over :data:`MAX_ID_CHARS`."""
    text = wire.as_str(value)
    return text if text is not None and len(text) <= MAX_ID_CHARS else None


def _shown(value: Any, limit: int = _MAX_PLAN_STRING) -> str | None:
    """*value* as a person sees it: control/bidi characters neutralized, redacted, capped.

    Redacted BEFORE the cap, so a secret the cap would cut through is matched
    whole rather than shown as an unmatched prefix. None when empty.
    """
    text = _safe(value, limit * 4)
    return (_redact(text)[:limit] or None) if text else None


def question_from_user_input(
    params: Mapping[str, Any],
    *,
    key: str,
    request_id: int | str,
    session_id: str,
    owner: tuple[str, str],
    created_at: float,
    runtime: Any,
    path: str | None,
    slot: str | None,
) -> PendingQuestion:
    """A held question for KAS's ``_kiro/userInput`` request *params*.

    ``{sessionId, toolCallId, question, options: [{title, description?,
    recommended?, subOptionsLabel?, subOptions?: [{title, description?}]}]}``
    (kiro-agent ``acp-type-covenant`` ``UserInputRequest``). Never None: a
    question with no usable option is a free-form one, which this path can ask.
    Options are kept in KAS's order, deduplicated by title; option ids are
    positional (``answer-<n>``) because KAS names none and takes the title back.
    """
    options: list[QuestionOption] = []
    seen: set[str] = set()
    recommended_seen = False
    for raw in wire.as_list(params.get("options"))[:_MAX_OPTIONS]:
        item = wire.as_mapping(raw) or {}
        answer = wire.as_str(item.get("title"))
        label = _shown(answer, _MAX_LABEL_CHARS)
        if answer is None or label is None or label in seen:
            continue
        seen.add(label)
        subs: list[SubOption] = []
        sub_seen: set[str] = set()
        for raw_sub in wire.as_list(item.get("subOptions"))[:_MAX_SUB_OPTIONS]:
            sub = wire.as_mapping(raw_sub) or {}
            sub_answer = wire.as_str(sub.get("title"))
            sub_label = _shown(sub_answer, _MAX_LABEL_CHARS)
            if sub_answer is None or sub_label is None or sub_label in sub_seen:
                continue
            sub_seen.add(sub_label)
            subs.append(
                SubOption(
                    label=sub_label,
                    description=_shown(sub.get("description"), _MAX_DESCRIPTION_CHARS),
                    answer=sub_answer[:_MAX_LABEL_CHARS],
                )
            )
        # One recommendation at most: a second would make "pre-select the
        # recommended answer" ambiguous, so the first one KAS marked wins.
        recommended = item.get("recommended") is True and not recommended_seen
        recommended_seen = recommended_seen or recommended
        options.append(
            QuestionOption(
                option_id=f"answer-{len(options)}",
                label=label,
                description=_shown(item.get("description"), _MAX_DESCRIPTION_CHARS),
                recommended=recommended,
                sub_options_label=_shown(item.get("subOptionsLabel"), _MAX_LABEL_CHARS),
                sub_options=tuple(subs),
                answer=answer[:_MAX_LABEL_CHARS],
            )
        )
    prompt = _shown(params.get("question"), _MAX_PROMPT_CHARS) or "The step has a question."
    return PendingQuestion(
        key=key,
        request_id=request_id,
        session_id=session_id,
        workflow_id=owner[0],
        node_id=owner[1],
        question_id=_kept_id(params.get("toolCallId")) or "question",
        prompt=prompt[:_MAX_PROMPT_CHARS],
        options=tuple(options),
        created_at=created_at,
        runtime=runtime,
        path=path,
        slot=slot,
        via=VIA_USER_INPUT,
    )


# ── Plans ──


def _plan_node(value: Any, depth: int, budget: list[int]) -> dict[str, Any] | None:
    """One ``WorkflowPlanNode`` as a surface draws it, or None past the caps."""
    item = wire.as_mapping(value)
    if item is None or depth > wire.MAX_PLAN_DEPTH or budget[0] <= 0:
        return None
    node_id = _shown(item.get("nodeId")) or _shown(item.get("id"))
    node_type = wire.as_str(item.get("type"))
    if node_id is None or node_type not in wire.NODE_TYPES:
        return None
    budget[0] -= 1
    children: list[dict[str, Any]] = []
    for key in ("steps", "branches"):
        for raw in wire.as_list(item.get(key)):
            child = _plan_node(raw, depth + 1, budget)
            if child is not None:
                children.append(child)
    included = wire.parse_included_from(item.get("includedFrom"))
    task = wire.as_mapping(item.get("task"))
    task_text = _shown(task.get("text")) if task else None
    model = wire.as_str(item.get("modelId"))
    return {
        "id": node_id,
        "type": node_type,
        "agent": _shown(item.get("agentName")) or _shown(item.get("agent")),
        "label": node_id,
        "model": _shown(model) if model and model != "auto" else None,
        "modelSource": _shown(item.get("modelSource")),
        "effort": _shown(item.get("effortLevel")),
        "effortSource": _shown(item.get("effortSource")),
        "maxIterations": wire.as_count(item.get("maxIterations")),
        "joinPolicy": _shown(item.get("joinPolicy")),
        "include": (
            {"recipe": _shown(included[0]), "path": _shown(included[1])} if included else None
        ),
        "task": (
            {"text": task_text, "truncated": task.get("truncated") is True}
            if task and task_text
            else None
        ),
        "children": children,
    }


def plan_nodes(workflow_plan: Mapping[str, Any] | None) -> list[dict[str, Any]] | None:
    """The steps a plan approval adds, as a tree; None when KAS sent no tree."""
    if workflow_plan is None:
        return None
    steps = wire.as_list(workflow_plan.get("steps"))
    if not steps:
        return None
    budget = [_MAX_PLAN_NODES]
    nodes = [n for n in (_plan_node(raw, 0, budget) for raw in steps) if n is not None]
    return nodes or None


def plan_view(workflow_plan: Mapping[str, Any] | None) -> dict[str, Any]:
    """What a plan approval keeps of KAS's ``workflowPlan``, every part capped.

    ``nodes`` is absent when KAS dropped the tree to stay under its size cap
    (``omitted: "steps"``) or sent no ``workflowPlan``; the plan's text is then
    the fallback.
    """
    out: dict[str, Any] = {}
    if workflow_plan is None:
        return out
    nodes = plan_nodes(workflow_plan)
    if nodes is not None:
        out["nodes"] = nodes
    kind = _shown(workflow_plan.get("kind"))
    if kind:
        out["kind"] = kind
    kept_raw = wire.as_list(workflow_plan.get("keptStepIds"))[:_MAX_PLAN_NODES]
    kept = [s for s in (_shown(k) for k in kept_raw) if s]
    if kept:
        out["keptStepIds"] = kept
    omitted = _shown(workflow_plan.get("omitted"))
    if omitted:
        out["omitted"] = omitted
    return out


def plan_payload(text: str | None, workflow_plan: Mapping[str, Any] | None) -> dict[str, Any]:
    """A plan approval's ``plan``: KAS's text (always sent) and :func:`plan_view`."""
    return {"text": text or "", **plan_view(workflow_plan)}


__all__ = [
    "VIA_BRIDGE",
    "VIA_USER_INPUT",
    "PendingQuestion",
    "QuestionOption",
    "SubOption",
    "dismiss_result_for",
    "is_question_request",
    "offers_a_tainted_answer",
    "plan_nodes",
    "plan_payload",
    "plan_view",
    "question_from_request",
    "question_from_user_input",
    "user_input_answered",
    "user_input_no_answer",
]
