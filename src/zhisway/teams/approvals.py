import json

from .models import Member, TeamError, identifier


def submit(member: Member, text: str) -> str:
    if not member.plan_required or not isinstance(text, str) or not text.strip():
        raise TeamError("当前成员没有待提交的 Plan，或正文为空。")
    encoded = (
        json.dumps(text, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )
    if len(encoded.encode("utf-8")) > 3600:
        raise TeamError("计划正文过长，请压缩计划后重新提交。")
    token = identifier()
    member.plan = {
        "id": token,
        "state": "pending",
        "text": text,
        "round": member.round_id,
    }
    return token


def decide(member: Member, token: str, approve: bool, feedback: str) -> None:
    if type(approve) is not bool or not isinstance(feedback, str):
        raise TeamError("计划审批结论无效。")
    if member.plan.get("id") != token or member.plan.get("state") != "pending":
        raise TeamError("该计划版本已失效。")
    member.plan.update(state="approved" if approve else "rejected", feedback=feedback)
