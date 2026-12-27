"""What a failed removal of an app's host leaves behind: the names to check by hand, and
the text the record keeps. Read by ``apps/hosts_sdk.py``, which re-exports them.
"""

from __future__ import annotations

from typing import Any

#: The longest one-line error a host's record keeps; the whole text is in its detail.
ERROR_LINE_CHARS = 400


def may_remain(job: Any) -> dict[str, str]:
    """The names of what *job*'s launch may have left in the cloud, for a check by hand.

    On the host view of a host whose removal failed (``may_remain``), so the owner's
    Forget confirm can name what may still cost money; and in the forget route's answer.
    """
    from kiro_crew.platform.defaults import LIGHTSAIL_PROVISIONER_ID
    from kiro_crew.platform.interfaces import BUILTIN_PROVISIONER_ID

    # The profile is a name from the owner's registry, which no app page is shown.
    names = {
        "provider_id": job.provider_id,
        "region": job.region,
        "tag": job.tag,
        "instance_id": job.instance_id,
    }
    if job.provider_id == BUILTIN_PROVISIONER_ID and job.tag:
        from kiro_crew.cloud import ec2

        names["stack"] = ec2.stack_name(job.tag)
        names["role"] = f"kirocrew-ec2-{job.tag}"
        names["instance_profile"] = f"kirocrew-ec2-{job.tag}"
    if job.provider_id == LIGHTSAIL_PROVISIONER_ID and job.tag:
        lane = getattr(job, "lane_state", None) or {}
        names["lightsail_instance"] = job.tag
        names["managed_node"] = job.instance_id or str(lane.get("node") or "")
        node = names["managed_node"] or f"named {job.tag}"
        arn = str(lane.get("instance_arn") or "")
        recorded = ", ".join(
            r
            for r in (
                f"Lightsail resource id {arn.rsplit('/', 1)[-1]}" if arn else "",
                f"EC2 instance id {lane.get('ec2_id')}" if lane.get("ec2_id") else "",
                f"managed node {lane.get('node')}" if lane.get("node") else "",
                f"activation {lane.get('activation_id')}" if lane.get("activation_id") else "",
                f"source object {lane.get('source_key')}" if lane.get("source_key") else "",
            )
            if r
        )
        match = (
            "Before deleting or deregistering anything, match it against what this launch "
            f"recorded: {recorded or 'nothing was recorded'}."
        )
        if str(job.removal_error or "").startswith("host_identity_mismatch"):
            # The name belongs to another instance, which removal kept on purpose.
            names["delete_by_hand"] = (
                f"The instance now named {job.tag} in the Lightsail console, Region "
                f"{job.region}, is not the one this launch created: keep it. {match}"
            )
            return names
        names["delete_by_hand"] = (
            f"In the Lightsail console, Region {job.region}, delete the instance {job.tag}. "
            f"In the Systems Manager console, Fleet Manager, same Region, deregister the "
            f"managed node {node}, and delete any activation or source object left. {match}"
        )
    return names


def removal_failure_texts(failure: Any) -> tuple[str, str]:
    """``(line, whole)`` for a failed removal: the record keeps both, redacted.

    *failure* is the exception the lane raised, or the text of an unconfirmed teardown.
    The line is the plain cause when the cloud call names one (``AWSError.summary``),
    else the message, cut by ``clip_words``; the whole text adds AWS's own words.
    """
    from kiro_crew.cloud.launch_failure_log import clip_words, kept_text

    message = str(failure)
    summary = str(getattr(failure, "summary", "") or "")
    detail = str(getattr(failure, "detail", "") or getattr(failure, "stderr", "") or "")
    if summary and detail:
        whole = f"{summary}\n{detail}"
    elif detail and detail not in message:
        whole = f"{message}\n{detail}"
    else:
        whole = message
    line = summary or (message.splitlines()[0] if message.strip() else type(failure).__name__)
    whole = whole or line
    return clip_words(kept_text(line), ERROR_LINE_CHARS), kept_text(whole)
