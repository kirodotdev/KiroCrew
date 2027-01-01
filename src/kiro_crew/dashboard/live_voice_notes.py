"""What the model of a live conversation is told beside the answers of its tools: why a call was not
done, and that something it said is not so.
"""

from __future__ import annotations

from typing import Any, Final, Mapping

from kiro_crew.dashboard.live_voice_places import NOT_OPEN, NOT_SHOWN, UNSEEN

NOT_ASKED: Final = {
    "error": "nobody asked for this: only the person's own words start or change work. Tell them "
    "what happened, and ask."
}
TOO_LATE: Final = {"error": "the person stopped the work since. Do nothing"}
CAN_BE_FOR_A_CARD: Final = {
    "error": "a task waits for a permission, and a yes or a no alone can be meant for that. You can "
    "not pass it on: the system asks them itself, or they click it in the app. Nothing was done: say "
    "so, and ask what they want done here."
}
FOR_A_CARD: Final = {
    "error": "these words answered the permission that was read to them. Do nothing more"
}
AT_ONCE: Final = {
    "error": "news came at the same moment, so it is not clear who asked for this. Ask the person "
    "to say once more what they want done."
}
SAID_MORE: Final = (
    "they said more after you called this. If they still want it, call it with all of it"
)
SPOKE_ON: Final = (
    "they were still speaking when you called this, and now they are done. Do all of what they "
    "said, this too if they still want it. Do not ask them to say it again"
)
THERE: Final = (
    "that text was typed already and was not typed again. If they want it twice, or here too, call "
    "this once more. For Return alone use press_key"
)
PART_THERE: Final = (
    "only a part of that text went in, and it was not typed again. Look what is there, and type "
    "what is missing"
)
OTHER_THERE: Final = (
    "a text is there already for what they asked, and this one was not typed after it. If it "
    "belongs there too, call this once more"
)
SAID_DONE: Final = (
    "you told them already that it is done, and it is not. Take that back now, in the same sentence"
)
HEARD_AGAIN: Final = {"error": "the sentence is played to another session, which does it"}
ONLY_QUIET: Final = {"error": "the person only asked you to be quiet. The work goes on"}
LEFT: Final = "The stop did not reach all: {} still works, or a part of it only the app can stop."
NOTHING_DONE: Final = (
    "[check] You said {}, and you have called no tool, so you did nothing. If they asked for "
    "something to be done, do it now with your tools, and speak only when it does not work. If it "
    "was so already, or they asked for nothing, say nothing."
)
NO_LOOK: Final = (
    "[check] You said {}, and you did not look. If they asked about something on their screen, call "
    "look now and go on from what it shows. If not, say nothing."
)
NOT_LOOKED: Final = (
    "[check] They did not hear that. Call look now, and answer from what it shows. When it is not "
    "there, press the likely one of the tabs that are not open, go on with what "
    "they asked for, and speak after that. Only when it is nowhere there, say it once more."
)
STUCK: Final = (
    "[check] You said {}. The last steps did not work, and what they asked for is not done. Give it "
    "to create_task now, whole, and say that it has started. Do not ask them. If no agent could do "
    "it either, say nothing."
)
#: The same for words that they did not hear, since the answers of the steps say something else.
UNSAID: Final = "[check] They did not hear your last words, {}, since "
NOT_SO: Final = (
    UNSAID + "not all of it is done: the last step was broken off. Only this was done whole: "
    "{done}. Say in one short sentence what is missing. Do nothing else."
)
NOTHING_CALLED: Final = (
    UNSAID + "you did nothing yet for what they said last: {asked}. What you did before was "
    "for an earlier request, and nothing was done in {app} since. If they asked for something to "
    "be done, do it now with your tools and speak after that. If not, say your answer once more."
)
FAILED: Final = (
    UNSAID + "the last step did not work. Try another way now, or say in one short sentence what "
    "is not done."
)
FOR_THEIR_CLICK: Final = (
    UNSAID
    + "the last step was not done: it waits for their own click. Say which one that is, in one "
    "short sentence."
)
NOT_SEEN: Final = (
    UNSAID + "it is not known whether the last step worked. Look now, and say what is so."
)
A_PART: Final = (
    UNSAID + "only a part of the last step was done. Do the rest now, or say what is missing."
)
SAVE_NOT_SHOWN: Final = (
    UNSAID + "nothing shows that the file was saved. Say that, in one short sentence."
)
NOT_SAVED: Final = (
    UNSAID + "you typed it and did not save yet, and they asked for both: {asked}. Save it now, "
    "with press_key cmd+s, and speak after that. If that app saves by itself, say that."
)
#: In the memory, after words of the person that a conversation ended with.
OVER: Final = "(The conversation ended here. That is only for me to do when it is asked again.)"
#: What a model hears that stays silent.
LEFT_OFF: Final = (
    "[check] The person hears nothing, and the last step was broken off. Only this was done whole: "
    "{done}. Say in one short sentence what is missing. Do nothing else."
)
DO_IT: Final = (
    "[check] The person hears nothing, and you have called no tool since they spoke. If they asked "
    "for something to be done, do it now, also when you did the same before: that was for another "
    "request. If not, answer them in one short sentence."
)
WHICH: Final = {"error": "one task was cancelled by these words already. Do nothing more"}
#: What an answer has when a part of the step is left: to the person, or to another try.
IN_PART: Final = frozenset({"outside_needs_click", "not_all_typed", "not_pressed", "for_no_task"})


def why_undone(answer: "Mapping[str, Any]") -> str:
    """What the model hears when it says that a step with this *answer* is done, or ``""``."""
    if "outside_needs_click" in answer:
        return FOR_THEIR_CLICK
    if {"error", "not_done"} & answer.keys():
        return FAILED
    if {UNSEEN, NOT_OPEN} & answer.keys():
        return NOT_SEEN
    if NOT_SHOWN in answer:
        return SAVE_NOT_SHOWN
    return A_PART if IN_PART & answer.keys() else ""
