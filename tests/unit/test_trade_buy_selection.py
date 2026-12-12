"""CPU-only selection-loop checks; no capture device or game input."""
from types import SimpleNamespace
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from plans.aura_base.src.services.vision_service import VisionService, MatchResult
from plans.resonance_pc.src.actions import _trade_buy_selection as m


class CpuVision:
    def __init__(self):
        self.core = VisionService()
        self.shapes = []

    def find_templates_batch(self, *, source_image, template_images, **options):
        assert options == m._match_args()
        self.shapes.append(("batch", source_image.shape))
        return self.core._find_templates_batch_sync(source_image, template_images, None, **options)

    def find_template(self, *, source_image, template_image, **options):
        assert options == m._match_args()
        self.shapes.append(("single", source_image.shape))
        return self.core._match_template_prepared(source_image, template_image, None, **options)


def product(pid="one", seed=1):
    rng = np.random.default_rng(seed)
    available = rng.integers(40, 230, (56, 80, 3), dtype=np.uint8)
    selected = np.rint(available.astype(float)*.4).astype(np.uint8)
    selected[10:25, 30:50] = 255
    return m.ProductTemplate(pid, pid, available, selected)


def catalog(*items):
    return m.ProductCatalog({item.product_id: item for item in items},
                            {item.name: item.product_id for item in items})


def frame(*rows, icon_left=10):
    result = np.full((545, 130, 3), 15, np.uint8)
    for image, top in rows:
        result[top+24:top+80, icon_left+8:icon_left+88] = image
    return result


class App:
    def __init__(self, pages, on_click=None):
        self.pages, self.page, self.on_click = pages, 0, on_click
        self.inputs, self.captures = [], 0
        self.cart = np.zeros((239, 382, 3), dtype=np.uint8)

    def capture(self, *, rect):
        assert rect == m.BUY_VIEW
        self.captures += 1
        image = np.zeros((552, 749, 3), dtype=np.uint8)
        image[7:, :130] = self.pages[self.page]
        image[:239, 367:] = self.cart
        return SimpleNamespace(success=True, image=image)

    def click(self, **point):
        self.inputs.append(("click", point))
        # Only the row's blue blank band responds, never its product icon.
        if self.on_click and 630 <= point["x"] <= 700:
            self.on_click(self, point)

    def move_to(self, **point):
        self.inputs.append(("move", point))

    def drag(self, **points):
        assert points["end_y"] < points["start_y"]
        self.inputs.append(("drag", points))
        self.page = min(self.page+1, len(self.pages)-1)

    @property
    def clicks(self):
        return [point for action, point in self.inputs if action == "click"]

    @property
    def drags(self):
        return [point for action, point in self.inputs if action == "drag"]


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    clock = [0.]
    monkeypatch.setattr(m.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0]+seconds))
    monkeypatch.setattr(m.time, "monotonic", lambda: clock[0])


def run(app, products, requested=None, vision=None, **options):
    return m.select_buy_products(app=app, vision=vision or CpuVision(), catalog=products,
        product_list=requested if requested is not None else list(products.names),
        check_cancelled=lambda: None, **options)


def test_confirmed_click_targets_blue_row_but_recognizes_only_icon_column():
    item, vision = product(), CpuVision()
    app = App([frame((item.available, 20))],
              lambda app, point: app.pages.__setitem__(0, frame((item.selected, 20))))
    result = run(app, catalog(item), vision=vision)
    assert result["selected_product_ids"] == ["one"] and not result["missing_products"]
    assert app.clicks == [{"x": 656, "y": 208}] and not app.drags
    assert vision.shapes == [("batch", (545, 130, 3)), ("single", (60, 84, 3))]
    click = next(entry for entry in result["scan_trace"] if entry["phase"] == "product_clicked")
    assert click["click_target"] == "row_blank" and click["template_rect"] == [18, 44, 80, 56]


def test_fake_interface_ignores_the_old_icon_center_click():
    item = product()
    original = frame((item.available, 20))
    app = App([original.copy()],
              lambda app, point: app.pages.__setitem__(0, frame((item.selected, 20))))
    app.click(x=558, y=212)
    assert np.array_equal(app.pages[0], original)
    app.click(x=656, y=208)
    assert not np.array_equal(app.pages[0], original)


def test_lost_click_retries_once_only_while_available():
    item = product()
    def clicked(app, point):
        if len(app.clicks) == 2:
            app.pages[0] = frame((item.selected, 20))
    app = App([frame((item.available, 20))], clicked)
    assert run(app, catalog(item))["selected_product_ids"] == ["one"]
    assert app.clicks == [{"x": 656, "y": 208}]*2


def cart_product():
    # A smooth icon tolerates the game's 96 -> 85 pixel cart scaling.
    item = product()
    available = cv2.GaussianBlur(item.available, (7, 7), 1.5)
    return m.ProductTemplate("water", "water", available, item.selected)


def add_to_cart(app, item):
    app.cart[126:176, 202:273] = cv2.resize(item.available, (71, 50))


def test_partial_stock_is_confirmed_by_a_new_stable_cart_icon_without_retry():
    item = cart_product()
    app = App([frame((item.available, 20))], lambda app, point: add_to_cart(app, item))
    result = run(app, catalog(item))
    assert result["selected_products"] == ["water"] and not result["missing_products"]
    assert result["quantity_unconfirmed_products"] == ["water"]
    assert result["warnings"][0]["code"] == "trade_product_quantity_unconfirmed"
    assert len(app.clicks) == 1
    assert [row["phase"] for row in result["scan_trace"]].count("cart_selection_confirmed") == 1


def test_partial_shelf_item_can_still_outscore_a_different_good_on_a_later_row():
    item = cart_product()
    second_row = item.available.copy()
    second_row[:4, :4] = 0
    lookalike = second_row.copy()
    lookalike[4:10, 4:10] = 0
    other = m.ProductTemplate("other", "other", lookalike, item.selected)
    app = App([frame((item.available, 20), (second_row, 150))], lambda app, point: add_to_cart(app, item))
    result = run(app, catalog(item, other), max_scan_rounds=1)
    assert result["selected_products"] == ["water"] and result["missing_products"] == ["other"]
    assert [click["y"] for click in app.clicks] == [208]
    assert any(e["phase"] == "competing_match_rejected" and e["product_id"] == "other"
               for e in result["scan_trace"])


@pytest.mark.parametrize("case", ["already_present", "transient", "competitor", "interrupted"])
def test_cart_does_not_confirm_preexisting_transient_or_competing_goods(case):
    item = cart_product()

    class CartApp(App):
        def capture(self, **kwargs):
            observation = super().capture(**kwargs)
            if case == "transient" and self.captures == 3:
                self.cart.fill(0)
            return observation

    def clicked(app, point):
        if len(app.clicks) == 1:
            add_to_cart(app, item)
            app.cart[0, 0] = 255
            if case == "interrupted":
                raise m.InputNotSent("paused")

    app = CartApp([frame((item.available, 20))], clicked)
    if case == "already_present":
        add_to_cart(app, item)
    items = catalog(item)
    if case == "competitor":
        # The shelf has an unambiguous winner, but the cart icon is closer to another good.
        resized = cv2.resize(cv2.resize(item.available, (71, 50)), (80, 56))
        items = catalog(item, m.ProductTemplate("other", "other", resized, item.selected))
    result = run(app, items, ["water"])
    assert len(app.clicks) == 1
    assert result["missing_products"] == ["water"]
    assert any(e["phase"] == "cart_selection_uncertain" for e in result["scan_trace"])


def test_failed_two_clicks_is_missing_not_fatal_or_retried_after_scrolling():
    item, other = product(), product("absent", 2)
    app = App([frame((item.available, 20))])
    result = run(app, catalog(item, other))
    assert not result["selected_products"] and len(app.clicks) == 2
    assert app.clicks == [{"x": 656, "y": 208}]*2
    assert result["missing_products"] == ["one", "absent"]
    assert result["warnings"][0]["reason"] == "selection_not_confirmed"


def test_uncertain_after_click_does_not_retry():
    item = product()
    app = App([frame((item.available, 20))], lambda app, point: app.pages.__setitem__(0, frame()))
    result = run(app, catalog(item))
    assert not result["selected_products"] and len(app.clicks) == 1


@pytest.mark.parametrize("interrupted", [False, True])
def test_retry_rejects_a_better_unrequested_match_on_the_same_row(interrupted):
    item = product()
    similar = item.available.copy()
    similar[:4, :4] = 0
    other = m.ProductTemplate("other", "other", similar, item.selected)

    def clicked(app, point):
        app.pages[0] = frame((other.available, 20))
        if interrupted and len(app.clicks) == 1:
            raise m.InputNotSent("paused")

    app = App([frame((item.available, 20))], clicked)
    result = run(app, catalog(item, other), ["one"])
    assert result["missing_products"] == ["one"] and len(app.clicks) == 1


def test_stable_rows_share_one_catalog_scan_but_each_click_is_confirmed():
    items = [product(), product("two", 2), product("three", 3)]
    vision = CpuVision()

    def view(count):
        return frame(*[(item.selected if i < count else item.available, 20 + 130*i)
                       for i, item in enumerate(items)])

    app = App([view(0)], lambda app, point: app.pages.__setitem__(0, view(len(app.clicks))))
    result = run(app, catalog(*items), ["three", "two", "one"], vision=vision)
    assert result["selected_product_ids"] == ["one", "two", "three"]
    assert [click["y"] for click in app.clicks] == [208, 338, 468]
    assert vision.shapes.count(("batch", (545, 130, 3))) == 1
    assert vision.shapes.count(("single", (60, 84, 3))) == 3
    assert [e["product_id"] for e in result["scan_trace"] if e["phase"] == "candidates_reused"] == ["two", "three"]
    # Initial stable pair, one confirmation per click and one fresh frame between clicks.
    assert app.captures == 2 + 3 + 2 and not app.drags


def test_selection_animation_rechecks_only_the_affected_icon_neighborhood():
    one, two, other = product(), product("two", 2), product("other", 3)
    vision = CpuVision()
    animated = frame((one.selected, 20), (two.available, 150))
    animated[120:130] = 175  # effect outside the clicked icon
    animated[185:187, 30:32] = 0  # a small flicker inside the next icon
    app = App([frame((one.available, 20), (two.available, 150)), animated,
               frame((one.selected, 20), (two.selected, 150))],
              lambda app, point: setattr(app, "page", app.page+1))
    result = run(app, catalog(one, two, other), ["one", "two"], vision=vision)
    assert result["selected_products"] == ["one", "two"]
    assert vision.shapes.count(("batch", (545, 130, 3))) == 1
    assert any(e["phase"] == "candidates_reused" and e["templates_checked"] == 3 for e in result["scan_trace"])


@pytest.mark.parametrize("size", [2, 4])
def test_delayed_change_to_similar_unrequested_item_requires_new_identity_competition(size):
    one, two = product(), product("two", 2)
    similar = two.available.copy()
    similar[:size, :size] = 0
    other = m.ProductTemplate("other", "other", similar, two.selected)
    vision = CpuVision()

    class DelayedChange(App):
        def capture(self, **kwargs):
            observation = super().capture(**kwargs)
            if self.captures == 3:  # first selected frame still contains the original second row
                self.pages[0] = frame((one.selected, 20), (other.available, 150))
            return observation

    app = DelayedChange([frame((one.available, 20), (two.available, 150))],
        lambda app, point: app.pages.__setitem__(0, frame((one.selected, 20), (two.available, 150))))
    result = run(app, catalog(one, two, other), ["one", "two"], vision=vision, max_scan_rounds=1)
    assert result["selected_products"] == ["one"] and result["missing_products"] == ["two"]
    assert len(app.clicks) == 1 and vision.shapes.count(("batch", (545, 130, 3))) == 2
    assert any(entry["phase"] == "competing_match_rejected" and entry["product_id"] == "two"
               for entry in result["scan_trace"])


def test_reuse_still_checks_rival_previously_matched_on_the_clicked_row():
    one = product()
    second_row = one.available.copy()
    second_row[:4, :4] = 0
    weaker_match = second_row.copy()
    weaker_match[4:10, 4:10] = 0
    two = m.ProductTemplate("two", "two", weaker_match, one.selected)
    # The global best for "one" initially masks its stronger match on row two.
    app = App([frame((one.available, 20), (second_row, 150))],
              lambda app, point: app.pages.__setitem__(0, frame((one.selected, 20), (second_row, 150))))
    result = run(app, catalog(one, two), max_scan_rounds=1)
    assert result["selected_products"] == ["one"] and result["missing_products"] == ["two"]
    assert [point["y"] for point in app.clicks] == [208]
    assert any(e["phase"] == "competing_match_rejected" for e in result["scan_trace"])


@pytest.mark.parametrize("interrupted", [False, True])
def test_unconfirmed_or_interrupted_click_invalidates_remaining_candidates(interrupted):
    one, two = product(), product("two", 2)
    vision = CpuVision()

    def clicked(app, point):
        if len(app.clicks) == 1:
            if interrupted:
                app.pages[0] = frame((one.selected, 20), (two.available, 150))
                raise m.InputNotSent("paused")
            app.pages[0] = frame((two.available, 150))
        else:
            app.pages[0] = frame((two.selected, 150))

    app = App([frame((one.available, 20), (two.available, 150))], clicked)
    result = run(app, catalog(one, two), vision=vision)
    assert result["selected_products"] == (["one", "two"] if interrupted else ["two"])
    assert [click["y"] for click in app.clicks] == [208, 338]
    assert vision.shapes.count(("batch", (545, 130, 3))) == 2


def test_cancel_before_using_cached_candidate_prevents_second_click():
    one, two = product(), product("two", 2)
    app = App([frame((one.available, 20), (two.available, 150))],
        lambda app, point: app.pages.__setitem__(0, frame((one.selected, 20), (two.available, 150))))

    def cancelled():
        if app.captures >= 4:
            raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        m.select_buy_products(app=app, vision=CpuVision(), catalog=catalog(one, two),
                              product_list=["one", "two"], check_cancelled=cancelled)
    assert len(app.clicks) == 1 and not app.drags


def test_new_frame_coordinates_are_used_after_each_confirmed_click():
    one, two = product(), product("two", 2)
    def clicked(app, point):
        app.pages[0] = (frame((one.selected, 20), (two.available, 250)) if len(app.clicks) == 1
                        else frame((one.selected, 20), (two.selected, 250)))
    app = App([frame((one.available, 20), (two.available, 150))], clicked)
    result = run(app, catalog(one, two), ["one", "two", "one"])
    assert result["selected_product_ids"] == ["one", "two"]
    assert app.clicks == [{"x": 656, "y": 208}, {"x": 656, "y": 438}]
    assert not app.drags


def test_start_current_view_and_scroll_down_without_rewind():
    item = product()
    app = App([frame(), frame((item.available, 150))],
        lambda app, point: app.pages.__setitem__(1, frame((item.selected, 150))))
    result = run(app, catalog(item))
    assert result["selected_product_ids"] == ["one"]
    assert len(app.drags) == 1 and app.inputs[0][0] == "move"


def test_unchanged_list_stops_after_two_scrolls():
    app = App([frame()])
    result = run(app, catalog(product()))
    assert result["stop_reason"] == "list_end" and len(app.drags) == 2
    assert not app.clicks


def test_partial_icon_is_not_clicked():
    top = 525
    item = product()
    hit = MatchResult(found=True, confidence=.99, rect=(18, top, 80, 56))
    vision = SimpleNamespace(find_templates_batch=lambda **kw: [hit])
    app = App([frame()])
    result = run(app, catalog(item), vision=vision, max_scan_rounds=1)
    assert not result["selected_products"] and not app.clicks
    assert any(entry["phase"] == "partial_icon" for entry in result["scan_trace"])


@pytest.mark.parametrize("hit", [MatchResult(confidence=float("nan"))])
def test_invalid_match_result_is_a_structured_failure(hit):
    with pytest.raises(m.TradeBuySelectionError, match="Invalid matching"):
        run(App([frame()]), catalog(product()),
            vision=SimpleNamespace(find_templates_batch=lambda **kw: [hit]))


def test_capture_failure_is_not_a_missing_product():
    app = SimpleNamespace(capture=lambda **kw: None)
    with pytest.raises(m.TradeBuySelectionError) as error:
        run(app, catalog(product()))
    assert error.value.code == "buy_capture_failed"


def test_cancel_after_click_stops_before_confirmation_or_retry():
    item = product()
    app = App([frame((item.available, 20))])
    def cancelled():
        if app.clicks:
            raise RuntimeError("cancelled")
    with pytest.raises(RuntimeError, match="cancelled"):
        m.select_buy_products(app=app, vision=CpuVision(), catalog=catalog(item),
                              product_list=["one"], check_cancelled=cancelled)
    assert len(app.clicks) == 1 and not app.drags


def test_catalog_loads_opaque_assets_and_caches_without_game_dependency():
    first = m.load_product_templates()
    assert first is m.load_product_templates()
    assert len(first.products) == 229
    assert sum(item.available is not None for item in first.products.values()) == 228
    assert all(item.available is None or not item.available.flags.writeable for item in first.products.values())


def test_real_quilt_crop_selects_correct_id_and_not_requested_paraffin():
    products = m.load_product_templates()
    fixture = Path(__file__).resolve().parents[1] / "fixtures/trade_product_templates/176_available.png"
    icon = np.asarray(Image.open(fixture))
    available = frame((icon[24:80, 8:88], 20))
    paraffin = next(item.name for item in products.products.values() if item.name == "\u77f3\u8721")
    app = App([available])
    result = run(app, products, [paraffin], max_scan_rounds=1)
    assert not app.clicks and result["missing_products"] == [paraffin]
    app = App([available], lambda app, point: app.pages.__setitem__(0,
               frame((products.products["176"].selected, 20))))
    result = run(app, products, [products.products["176"].name, paraffin], max_scan_rounds=1)
    assert result["selected_product_ids"] == ["176"] and result["missing_products"] == [paraffin]
