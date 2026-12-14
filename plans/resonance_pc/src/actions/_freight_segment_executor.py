"""Run a confirmed freight segment and replan at its settled destination."""

import asyncio

from packages.resonance_shared.freight_parameters import WULIN_CITY_ID

from . import city_trade_flow_pc_actions as flow
from ._freight_carriage import CarriageReturnUnconfirmed, CarriageUnavailable


async def _main(page, options, trade_fields=None):
    if page == "city_main":
        return page
    reporter = flow._ACTIVE_PROGRESS_REPORTER.get() if page == "shop_page" and trade_fields else None
    if reporter is not None:
        await reporter.emit("city_trade", "progress", **trade_fields, data={"operation": {
            "key": "city_trade.return", "label": "离开交易所", "state": "started", "detail": {"source_page": "shop_page"}}})
    result = await flow.tracked_to_thread(flow.resonance_pc_go_city_main_direct,
                                          app=options["app"], vision=options["vision"])
    if result.get("success") is not True or result.get("page_state") != "city_main":
        flow._raise_error("trade_main_not_restored", "未确认返回站场主界面", result)
    if reporter is not None:
        await reporter.emit("city_trade", "progress", **trade_fields, data={"operation": {
            "key": "city_trade.return", "label": "已返回站场", "state": "completed",
            "detail": {"source_page": "shop_page", "main_confirmed": True}}})
    return "city_main"


class _VisitTrade:
    """Sell before the next choice. A confirmed shop menu can be reused for buying."""

    def __init__(self, options, journal, jiaozi=None):
        self.options = options
        self.journal = journal
        self.jiaozi = jiaozi
        self.common = {k: options[k] for k in ("app", "vision", "ocr", "city_shop_data",
                                               "negotiation_max_attempts", "engine")}
        self.common["context"] = options["recovery_context"]
        self.segment = 0
        self.offset = 0
        self.previous_sale = None

    async def _entry(self, page):
        if page == "city_main":
            # The exchange entry checks the planned city's badge before clicking.
            panel = await flow.tracked_to_thread(flow._open_city_panel_from_main,
                                                 app=self.common["app"], vision=self.common["vision"],
                                                 identify_city=False)
            if panel.get("success") is not True or panel.get("page_state") != "city_panel":
                flow._raise_error("open_city_panel_failed", "未确认到站城市面板", panel)
        elif page != "city_panel":
            flow._raise_error("unexpected_page_state_before_city_trade", "无法从当前页面进入交易所",
                              {"page_state": page})

    async def sell(self, city, index, raise_to_cap, page, fields, *, empty_start=False):
        async def operation():
            if empty_start:
                flow._check_trade_cancelled()
                flow.logger.info("[FreightTrade] skipped sale city=%s reason=confirmed_empty_cargo", city)
                return {"success": True, "current_city": city, "page_state": page, "sell_node": None,
                        "sell_raise_to_cap": False, "sell": {
                            "success": True, "page_state": page, "sold_confirmed": False,
                            "sell_result": "empty_cargo", "skipped": True,
                            "selection": {"status": "empty_cargo", "clicks": [],
                                          "source": "startup_profile" if index == 0 else "empty_leg"},
                            "negotiation": {"skipped": True, "requested_to_cap": False}}}
            await self._entry(page)
            return await flow._execute_freight_city_trade(
                auto_trade_goods_investment=bool(index and self.jiaozi is None
                                                 and self.options["auto_trade_goods_investment"]),
                trade_goods_investment_mode=self.options["trade_goods_investment_mode"],
                current_city=city, buy_products=[], books_used=0, sell_raise_to_cap=raise_to_cap,
                buy_bargain_to_cap=False, return_to_main=False, progress_context=fields, **self.common)
        sale = await self.journal.run(self.segment, index, "sell", operation,
                                      intent={"city": city, "raise_to_cap": raise_to_cap})
        expected_page = page if empty_start else "shop_page"
        if sale.get("success") is not True or sale.get("page_state") != expected_page:
            flow._raise_error("sell_transaction_not_confirmed", "本段到站卖货未确认", sale)
        return sale

    async def __call__(self, index, leg, raise_to_cap, page, fields):
        city = leg["from_city"]
        sale = self.previous_sale if index == self.offset else await self.sell(city, index, raise_to_cap, page, fields)
        if index != self.offset:
            page = sale["page_state"]
        products = list(leg.get("buy_products") or [])
        books = int(leg.get("books_used") or 0)
        bargain = bool(leg.get("bargain_to_cap"))
        intent = {"city": city, "products": products, "books": books, "bargain": bargain}
        if self.jiaozi is not None:
            returning = leg["from_city_id"] == WULIN_CITY_ID
            delivering = leg["to_city_id"] == WULIN_CITY_ID
            if returning and not products and not self.jiaozi.request.get("allow_empty_return", True):
                flow._raise_error("jiaozi_empty_return_forbidden", "已禁止空货舱返程，未出发。", {"leg": leg})
            ids = leg.get("buy_product_ids") or []
            intent.update(destination=leg["to_city_id"], product_ids=ids)
            if products:
                if (returning == delivering or len(ids) != len(products)
                        or len(set(ids)) != len(ids) or not self.jiaozi.affordable(leg)):
                    flow._raise_error("jiaozi_invalid_order", "交子货单不完整或超出预计可用额度。", {"leg": leg})
            elif delivering or ids or books or leg.get("buys") or (not returning and self.offset):
                flow._raise_error("jiaozi_invalid_order", "仅允许开局调位或按设置从武林源空返。", {"leg": leg})

        async def purchase():
            if not products:
                return {"success": True, "page_state": await _main(page, self.options, fields),
                        "current_city": city, "buy": None}
            if page != "shop_page":
                await self._entry(page)
            entry = {"success": True, "page_state": "shop_page"} if page == "shop_page" else None
            if entry and sale.get("current_city") == city:
                entry["sale_return_menu_ready"] = (sale.get("sell") or {}).get("back")
            return await flow._execute_freight_city_trade(
                current_city=city, buy_products=products, books_used=books,
                sell_raise_to_cap=False, buy_bargain_to_cap=bargain,
                perform_sale=False, shop_entry=entry, progress_context=fields, **self.common)
        try:
            trade = await self.journal.run(self.segment, index, "buy", purchase, intent=intent)
            if self.jiaozi is not None and products:
                buy = trade.get("buy") or {}
                # The sell page distinguishes local goods already on board from an empty train.
                if (buy.get("success") is True and buy.get("buy_result") == "skipped"
                        and (sale.get("sell") or {}).get("sell_result") == "no_sellable_goods"):
                    trade["carrying_local_goods"] = True
                elif not self.jiaozi.purchase_confirmed(buy):
                    flow._raise_error("jiaozi_purchase_unconfirmed", "未确认买入或已有本地货物，已停止发车。",
                                      {"city_trade": trade, "leg": leg})
        except BaseException as exc:
            detail = getattr(exc, "detail", None) or {}
            detail["city_trade"] = {**(detail.get("city_trade") or {}),
                                    **{key: sale[key] for key in ("sell", "sell_node", "sell_raise_to_cap",
                                                                  "trade_goods_investment") if key in sale}}
            exc.detail = detail
            raise
        return {**trade, **{key: sale[key] for key in ("sell", "sell_node", "sell_raise_to_cap",
                                                         "trade_goods_investment") if key in sale}}


def _fields(index, count, city):
    return {"leg_index": index, "leg_count": count, "city_index": index, "city_count": count + 1,
            "from_city": city, "to_city": city, "current_city": city}


async def run_freight_segments(*, plan, start_page_state, ledger, stock, journal, replan,
                               passenger_session=None, prepare_passenger=None, empty_start=False, **options):
    """The compiled plan is a preview except for the complete first segment."""
    trade = _VisitTrade(options, journal, ledger.jiaozi)
    session = passenger_session
    trailer = options.get("trailer_plan")
    page = start_page_state
    opening_visits = []
    history = []
    formation_changes = []
    final_sale = None
    terminal = {}
    rejected = set()
    route_status = None

    async def read_passenger_on_arrival(leg, index, page, city_trade):
        nonlocal session
        if ledger.has_fatigue_after_arrival(leg, city_trade):
            page, session = await prepare_passenger(leg, index, page)
        return page

    try:
        start_city = plan["route"][0]["from_city"]
        start_fields = _fields(0, len(plan["route"]), start_city)
        flow._check_trade_cancelled()
        if options["auto_black_moon_local_purchase"]:
            start_rest = await flow._execute_freight_rest_stop(
                city_name=start_city, city_index=0, page_state=page,
                purchase_table=options["black_moon_purchase_table"], record_scope=options["black_moon_purchase_record_scope"],
                catalog=options["black_moon_catalog"], purchase_visits=opening_visits,
                progress_context=start_fields, water_selection=None, route=plan["route"],
                travel_costs=options["recovery_travel_costs"], context=options["recovery_context"],
                **{k: options[k] for k in ("engine", "app", "ocr", "vision", "city_shop_data", "persistent_data")})
            page = start_rest["page_state"]
        trade.previous_sale = await trade.sell(start_city, 0, False, page, start_fields, empty_start=empty_start)
        page = trade.previous_sale["page_state"]

        while plan.get("status") == "ok" and plan.get("route"):
            flow._check_trade_cancelled()
            segment = plan["committed_segment"]
            legs = segment["route"]
            if not legs or len(legs) != segment["leg_count"] or legs != plan["route"][:len(legs)]:
                flow._raise_error("invalid_committed_segment", "本段与路线前缀不一致", segment)
            if ledger.jiaozi is not None and (
                len(legs) != 1 or segment.get("to_city_id") != legs[0]["to_city_id"]
                or segment.get("from_city_id") != legs[0]["from_city_id"]
                or (ledger.route and ledger.route[-1]["to_city_id"] != legs[0]["from_city_id"])
            ):
                flow._raise_error("invalid_jiaozi_segment", "交子模式必须逐程核对出发地和目的地后结算。", segment)
            count = ledger.visit_offset + len(plan["route"])
            trade.segment, trade.offset = len(history), ledger.visit_offset
            target = segment["formation_id"]
            if stock is not None and target != stock.current_id:
                reporter = flow._ACTIVE_PROGRESS_REPORTER.get()
                fields = _fields(trade.offset, count, legs[0]["from_city"])
                page = await _main(page, options, fields)
                try:
                    while stock.current_id != target:
                        before = stock.current_id
                        change = {"segment": trade.segment, "visit": trade.offset, "from": before, "to": target}
                        formation_changes.append(change)
                        if reporter is not None:
                            await reporter.emit("carriage", "started", **fields,
                                                data={"segment": trade.segment, "requested": target})
                        try:
                            change["receipts"] = await stock.apply(target, context=options["recovery_context"], engine=options["engine"],
                                              journal=journal, segment=trade.segment, visit=trade.offset)
                        except CarriageReturnUnconfirmed:
                            change["saved_return_unconfirmed"] = True
                            page = await _main("unknown", options)
                        change["confirmed"] = stock.current_id
                        if before == stock.current_id:
                            flow._raise_error("formation_change_unconfirmed", "换厢回执未确认编组变化",
                                              {"formation": before, "target": target})
                        if reporter is not None:
                            await reporter.emit("carriage", "completed", **fields, data={
                                "segment": trade.segment, "mounted": stock.current_id, "formation_confirmed": True})
                except CarriageUnavailable as exc:
                    change.update(reason=str(exc), confirmed=stock.current_id)
                    if reporter is not None:
                        await reporter.emit("carriage", "skipped", **fields, data={"reason": str(exc)})
                    page = await _main("unknown", options)
                    key = (stock.current_id, target)
                    if key in rejected:
                        stock.exclude_target(target)
                    rejected.add(key)
                    plan = await replan(legs[0]["from_city_id"], ledger, stock, trade.previous_sale)
                    continue
            if session is not None:
                session.commit_segment([*ledger.route, *plan["route"]], segment, visit_offset=trade.offset,
                                       segment_number=trade.segment, seat_capacity=segment["seat_capacity"], journal=journal)
            if trailer is not None:
                trailer.replan(plan["route"], visit_offset=trade.offset)
            segment_session = session
            before_batches = len(segment_session.batches) if segment_session else 0
            stage = {"number": trade.segment, "visit_offset": trade.offset, "kind": segment["kind"],
                     "formation_id": target, "planned_leg_count": len(legs)}
            history.append(stage)
            final_sale = None
            execution = await flow._execute_route(
                route=legs, start_page_state=page, visit_offset=trade.offset, preview_leg_count=count,
                visit_trade=trade, journal=journal, segment_number=trade.segment,
                wants_passengers=segment["kind"] == "passenger", opening_visits=opening_visits,
                **({"passenger_session": segment_session} if segment_session is not None else {}),
                **({"on_arrival": read_passenger_on_arrival}
                   if prepare_passenger is not None and segment_session is None else {}),
                **{**options, "auto_rubbish_recycling": options["auto_rubbish_recycling"] and not ledger.recycled})
            opening_visits = []
            page = execution["page_state"]
            revenue = sum((batch["trip"]["expected_revenue"] for batch in segment_session.batches[before_batches:]
                           if batch["status"] == "settled"), 0) if segment_session else 0
            route_status = execution["status"]
            if route_status != "completed":
                ledger.record(legs, execution, None, revenue, plan=plan)
                stage.update(status=route_status, completed_leg_count=ledger.visit_offset - trade.offset)
                break
            partial_sale = None
            try:
                if session and (session.loaded_destination is not None or session.requires_manual_completion):
                    flow._raise_error("passenger_batch_unsettled", "尚有乘客未确认结客", session.snapshot())
                done = execution["completed_route"]
                last = done[-1]
                index = trade.offset + len(done)
                # A confirmed empty cargo remains empty without a purchase. A local-goods
                # marker at the last exchange is not evidence of an empty train.
                previous = (trade.previous_sale or {}).get("sell") or {}
                empty_leg = (ledger.jiaozi is not None and not last.get("buy_products")
                             and previous.get("sell_result") == "empty_cargo")
                final_sale = await trade.sell(last["to_city"], index, bool(last.get("raise_to_cap")),
                                              page, _fields(index, count, last["to_city"]),
                                              **({"empty_start": True} if empty_leg else {}))
                if (ledger.jiaozi is not None and last.get("buy_products")
                        and (final_sale.get("sell") or {}).get("sold_confirmed") is not True):
                    flow._raise_error("jiaozi_sale_unconfirmed", "交子货单未确认卖出，已停止后续交易。",
                                      {"city_trade": final_sale, "leg": last})
            except BaseException as exc:
                partial_sale = (getattr(exc, "detail", {}) or {}).get("city_trade")
                raise
            finally:
                ledger.record(legs, execution, final_sale or partial_sale, revenue, plan=plan)
                stage["completed_leg_count"] = ledger.visit_offset - trade.offset
            stage.update(status="completed", passenger_declined=bool(execution.get("passenger_declined")))
            page = final_sale["page_state"]
            trade.previous_sale = final_sale
            rejected.clear()
            plan = await replan(last["to_city_id"], ledger, stock, final_sale)
            flow._check_trade_cancelled()
        else:
            city = ledger.route[-1]["to_city_id"] if ledger.route else None
            if not ledger.may_finish(city, plan) or plan.get("status") not in {
                    "no_plan", "fixed_route_infeasible", "segment_goal_reached"}:
                terminal.update(status="stopped", reason=plan.get("reason") or plan.get("status"),
                                remaining_plan=plan)
        if route_status != "cancelled" and page in {"shop_page", "city_panel", "city_main"}:
            flow._check_trade_cancelled()
            fields = _fields(ledger.visit_offset, ledger.visit_offset, final_sale["current_city"]) if (
                final_sale and final_sale.get("current_city")) else None
            page = await _main(page, options, fields)
            if final_sale:
                recovery = options.get("recovery_session")
                negotiation = (final_sale.get("sell") or {}).get("negotiation") or {}
                if recovery and negotiation.get("actual_fatigue_used"):
                    recovery.invalidate_fatigue()
                final_sale = {**final_sale, "page_state": page}
                if (route_status == "completed" and not terminal and recovery
                        and recovery.planned_water_due(ledger.visit_offset)):
                    city = ledger.route[-1]["to_city"]
                    terminal_water = await recovery.check(
                        city_name=city, city_index=ledger.visit_offset, page_state=page,
                        phase="after_final_sale", confirm_after_trade=True, water_only=True,
                    )
                    page = terminal_water["page_state"]
    except (Exception, asyncio.CancelledError) as exc:
        code = str(getattr(exc, "code", type(exc).__name__))
        status = "cancelled" if isinstance(exc, asyncio.CancelledError) or "cancel" in code.lower() else "failed"
        if session is not None:
            snapshot = session.mark_failure(exc)
            context = options.get("recovery_context")
            if isinstance(getattr(context, "data", None), dict):
                context.data["freight_passenger"] = snapshot
        if history and history[-1].get("status") is None:
            history[-1]["status"] = status
        if isinstance(exc, asyncio.CancelledError):
            raise
        error = {"code": code, "message": str(exc),
                 "detail": getattr(exc, "detail", {}) or {}}
        flow.attach_evidence(error, flow.evidence_from(exc))
        terminal.update(status=status, reason=code, error=error)
        page = "unknown"
    execution = {**ledger.summary(), **terminal, "page_state": page, "segments": history,
                 "freight_run_id": journal.run_id,
                 "formation_changes": formation_changes}
    if stock is not None:
        execution["current_formation_id"] = stock.current_id
    return execution, final_sale
