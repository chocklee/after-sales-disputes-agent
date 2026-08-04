"""判定决策表（IMPLEMENTATION.md §6.4 R1-R6）：规则优先，LLM 兜底。

输入：证据摘要（EvidenceBundle 的规则可判定部分）。
输出：命中返回 Verdict(source="rule")；未命中返回 None → 交 LLM 裁决器。
"""

from __future__ import annotations

from asda_core.enums import IssueType, Liability
from asda_core.models import PolicyCitation, Verdict

from asda_rules.logistics import LogisticsAnalysis


class RuleInput:
    """规则层判定所需的最小证据集。"""

    def __init__(
        self,
        logistics: LogisticsAnalysis,
        *,
        buyer_reports_lost: bool = False,
        buyer_reports_damage: bool = False,
        buyer_wants_return: bool = False,
        buyer_address_error: bool = False,
        buyer_refused: bool = False,
        changed_mind_after_window: bool = False,
        damage_photo_evidence: bool = False,
        fba_return_reason_code: str | None = None,
    ) -> None:
        self.logistics = logistics
        self.buyer_reports_lost = buyer_reports_lost
        self.buyer_reports_damage = buyer_reports_damage
        self.buyer_wants_return = buyer_wants_return
        self.buyer_address_error = buyer_address_error
        self.buyer_refused = buyer_refused
        self.changed_mind_after_window = changed_mind_after_window
        self.damage_photo_evidence = damage_photo_evidence
        self.fba_return_reason_code = fba_return_reason_code

    def has_anomaly(self, anomaly_type: str) -> bool:
        return any(a.type == anomaly_type for a in self.logistics.anomalies)


def _verdict(
    issue_type: IssueType,
    liability: Liability,
    action: str,
    policy_id: str,
    reason_zh: str,
    needs_human: bool = False,
) -> Verdict:
    return Verdict(
        issue_type=issue_type,
        liability=liability,
        confidence=1.0,
        policy_citations=[PolicyCitation(policy_id=policy_id)],
        suggested_action=action,  # type: ignore[arg-type]  # action 均为 Literal 合法值
        needs_human=needs_human,
        reason_zh=reason_zh,
        source="rule",
    )


def adjudicate_by_rules(inp: RuleInput) -> Verdict | None:
    """按优先级匹配决策表；命中即返回，未命中返回 None（交 LLM）。"""
    L = inp.logistics

    # FBA 路径：无外部轨迹，退货原因码即主要证据（H2 卡点应对）
    if not L.has_external_tracking and inp.fba_return_reason_code:
        code = inp.fba_return_reason_code.upper()
        if code in {"DAMAGED", "DEFECTIVE", "BROKEN"}:
            return _verdict(IssueType.DAMAGED, Liability.SELLER, "refund", "amz-us-return-5.1",
                            "FBA 退货原因码为破损/缺陷，卖家责任（政策路径，人工确认后执行）", needs_human=True)
        if code in {"UNWANTED", "NO_LONGER_WANTED"}:
            return _verdict(IssueType.NOT_AS_DESCRIBED, Liability.BUYER, "reject", "amz-us-return-4.2",
                            "FBA 退货原因码为不想要，买家责任")
        return None

    # R1: 已签收 + 签收证明完整 + 买家称未收到 → 争议，人工仲裁
    if L.delivered and inp.buyer_reports_lost and L.delivery_proof.signature:
        return _verdict(IssueType.LOST, Liability.BUYER, "investigate", "amz-us-a2z-3.2",
                        "已签收且有签收证明但买家称未收到：争议，发送签收证据并转人工", needs_human=True)

    # R7: 包裹退回寄件人（终态）→ 按退回原因细分（先于 R2/R3 通用物流异常）
    if inp.has_anomaly("returned_to_sender"):
        # 7a: 买家地址错误 → 买家责任（重新派送需买家付运费）
        if inp.buyer_address_error:
            return _verdict(IssueType.NOT_AS_DESCRIBED, Liability.BUYER, "reject", "amz-us-return-4.2",
                            "退回因买家地址错误：买家责任，拒绝退款；重新派送需买家承担运费")
        # 7b: 买家拒收/拒绝签收 → 买家责任（提供退回轨迹证据）
        if inp.buyer_refused:
            return _verdict(IssueType.NOT_AS_DESCRIBED, Liability.BUYER, "reject", "amz-us-return-4.2",
                            "买家拒收导致退回：买家责任，拒绝退款（附退回轨迹证据）")
        # 7c: 运输中破损退回 → 卖家责任退款 + 可向物流索赔
        if inp.buyer_reports_damage:
            return _verdict(IssueType.DAMAGED, Liability.SELLER, "refund", "amz-us-return-5.1",
                            "运输破损导致退回：卖家责任，退款后可向物流索赔", needs_human=True)
        # 7d: 其余（物流原因/无法投递）→ 卖家责任，人工确认退款（验货后执行）
        return _verdict(IssueType.OTHER, Liability.SELLER, "refund", "amz-us-undeliverable-6.1",
                        "无法投递退回（非买家原因）：卖家责任退款（验货后执行），可向物流索赔", needs_human=True)

    # R2: 物流异常（无揽收/停滞）+ 在途 → 卖家/物流责任
    if (inp.has_anomaly("no_pickup_48h") or inp.has_anomaly("stalled_7d")) and not L.delivered:
        return _verdict(IssueType.LOST, Liability.SELLER, "refund", "amz-us-a2z-3.2",
                        "物流异常（无揽收/停滞超期）且未妥投：卖家/物流责任，退款或调查")

    # R3: 派送失败 + 地址错误（买家提供）→ 买家责任
    if inp.has_anomaly("delivery_failed") and inp.buyer_address_error:
        return _verdict(IssueType.NOT_AS_DESCRIBED, Liability.BUYER, "reject", "amz-us-return-4.2",
                        "派送失败且为买家地址错误：买家责任，拒绝或重新派送需买家付费")

    # R4: 买家拒收 / 超退货窗口改变主意 / 明确退货意愿（且非破损非丢件）→ 买家责任
    if inp.buyer_refused or inp.changed_mind_after_window or (
        inp.buyer_wants_return and not inp.buyer_reports_damage and not inp.buyer_reports_lost
    ):
        return _verdict(IssueType.NOT_AS_DESCRIBED, Liability.BUYER, "reject", "amz-us-return-4.2",
                        "买家拒收、超窗口改变主意或明确退货意愿：买家责任，拒绝模板")

    # R5: 破损（买家报告或图片证据）+ 运输窗口内报告 → 卖家责任
    if (inp.damage_photo_evidence or inp.buyer_reports_damage) and not inp.has_anomaly("late_damage_report"):
        return _verdict(IssueType.DAMAGED, Liability.SELLER, "replacement", "amz-us-return-5.1",
                        "运输窗口内报破损（买家报告或图片证据）：卖家责任，补发或退款")

    # R6: 政策硬性条款（类目规则等）——由调用方注入专用规则；骨架预留
    return None
