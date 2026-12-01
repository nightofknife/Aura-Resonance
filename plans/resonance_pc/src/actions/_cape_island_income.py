"""Collect the tax-adjusted island income shown on the revenue overview."""
from __future__ import annotations

from dataclasses import dataclass
import re

from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope
from ....aura_base.src.actions._shared import resolve_template_path
from ....aura_base.src.services.interaction_service import InputSession, InteractionService
from ....aura_base.src.services.observation_service import CaptureError, Frame, Observation, ObservationService
from ._navigation_templates import MIRAGE_ISLAND_REVENUE


_PENDING_ROI = (860, 626, 214, 26)
_WALLET_ROI = (1110, 23, 132, 26)
_BUTTON_ROI = (1084, 612, 178, 74)
# 1280×720 client crop (1098, 626, 142, 43) from the 2026-12-01 revenue overview.
_BUTTON_TEMPLATE = "templates/commerce/island_income/collect.png"
_READ_TIMEOUT = 25.0
_SETTLEMENT_TIMEOUT = 15.0


class IslandIncomeError(RuntimeError):
    def __init__(self, code, message, detail):
        super().__init__(message)
        self.code, self.message, self.detail = code, message, detail

    def to_dict(self):
        return {"code": self.code, "message": self.message, "detail": self.detail}


@dataclass(frozen=True)
class _IncomePage:
    frame: Frame
    pending: int
    wallet: int
    button: Observation | None


def _read_amount(ocr, frame, roi):
    result = ocr.recognize_text(frame.crop(roi).rgb_image(), recognition_only=True)
    text = str(result.text or "").strip()
    if result.found and float(result.confidence) >= .95 and re.fullmatch(r"[0-9]+", text):
        return int(text)
    return None


def _collect(app, ocr, vision, engine, scope):
    reader = ObservationService(app=app, vision=vision, ocr=ocr)
    interaction = InteractionService(app, reader)
    overview_path = resolve_template_path(engine, vision, MIRAGE_ISLAND_REVENUE.path)
    button_path = resolve_template_path(engine, vision, _BUTTON_TEMPLATE)
    detail = {"click_submitted": False}

    def read_page(phase_scope, *, need_button):
        try:
            frame = reader.capture(scope=phase_scope, roi=(0, 0, 1280, 720))
        except CaptureError as exc:
            detail["last_observation"] = {"reason": str(exc)}
            return None
        anchor = reader.match_template(frame, overview_path, scope=phase_scope,
                                       roi=MIRAGE_ISLAND_REVENUE.roi, **MIRAGE_ISLAND_REVENUE.match_kwargs())
        if anchor.state != "present":
            detail["last_observation"] = {"overview": anchor.state, "reason": anchor.reason}
            return None
        pending = _read_amount(ocr, frame, _PENDING_ROI)
        phase_scope.checkpoint()
        wallet = _read_amount(ocr, frame, _WALLET_ROI)
        detail["last_observation"] = {"pending": pending, "wallet": wallet}
        if pending is None or wallet is None:
            return None
        button = None
        if need_button and pending > 0:
            button = reader.match_template(frame, button_path, scope=phase_scope,
                                           roi=_BUTTON_ROI, threshold=.94, use_grayscale=False)
            detail["last_observation"]["button"] = button.state
            if button.state != "present":
                return None
        return _IncomePage(frame, pending, wallet, button)

    def confirm(phase_scope, *, need_button, accept=None):
        return interaction.confirm(
            lambda: read_page(phase_scope, need_button=need_button), scope=phase_scope,
            accept=accept, before_probe=False, poll_seconds=.25, stable_scans=2,
            equivalent=lambda a, b: (
                a.frame.id != b.frame.id and a.frame.target_identity == b.frame.target_identity
                and (a.pending, a.wallet) == (b.pending, b.wallet)
                and (a.button is None or a.button.client_center == b.button.client_center)
            ),
        )

    before = confirm(scope.child(_READ_TIMEOUT), need_button=True)
    if before is None:
        raise IslandIncomeError("island_income_unreadable", "未能确认营收概览上的金额或收钱按钮。", detail)
    receipt = {"pending_before": before.pending, "wallet_before": before.wallet}
    if before.pending == 0:
        return {**receipt, "success": True, "status": "skipped", "reason": "no_income",
                "pending_after": 0, "wallet_after": before.wallet, "collected_amount": 0}

    expected = before.wallet + before.pending
    detail.update(receipt, expected_wallet=expected)
    logger.info("蜃息岛收钱 待领=%s 钱包=%s 预计到账后=%s", before.pending, before.wallet, expected)
    # A click animation or a still-visible button can accompany the old balances.
    # Submit exactly once, and only observe the two balances during settlement.
    interaction.click(before.button, frame=before.frame, scope=scope, session=InputSession(), move_duration=0)
    detail["click_submitted"] = True
    after = confirm(scope.child(_SETTLEMENT_TIMEOUT), need_button=False, accept=lambda page: (
        page.frame.target_identity == before.frame.target_identity and page.pending == 0 and page.wallet == expected
    ))
    if after is None:
        raise IslandIncomeError("island_income_settlement_unconfirmed",
                               "已点击收钱，未能确认当前收益归零且钱包足额到账。", detail)
    logger.info("蜃息岛收益已到账 待领=%s 钱包=%s 领取=%s", after.pending, after.wallet, before.pending)
    return {**receipt, "success": True, "status": "collected", "reason": None,
            "pending_after": after.pending, "wallet_after": after.wallet, "collected_amount": before.pending}


async def collect_island_income(*, app, ocr, vision, engine):
    """Read the current overview, collect once if due, and remain on the overview."""
    scope = OperationScope(parent=current_operation_scope(), target=getattr(app, "target_runtime", None),
                           cancel_check=is_current_task_cancel_requested)
    return await scope.run_async(_collect, app, ocr, vision, engine, scope)
