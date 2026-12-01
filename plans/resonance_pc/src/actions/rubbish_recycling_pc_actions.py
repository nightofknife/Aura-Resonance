"""Action entry point for rubbish recycling on the Resonance Windows client."""

from __future__ import annotations

from typing import Any, Dict

from packages.aura_core.api import action_info, requires_services

from ..services.city_shop_data_pc_service import ResonancePcCityShopDataService
from ._rubbish_recycling_flow import (
    DEFAULT_LOCATION_FILE_PATH,
    check_rubbish_recycling_cancelled as _check_cancelled,
    execute_rubbish_recycling_from_city_panel,
)


@action_info(
    name="resonance_pc.execute_rubbish_recycling_from_city_panel",
    public=True,
    read_only=False,
    description="Enter an eligible city's rubbish station, recycle all rubbish once, and return to the city panel.",
)
@requires_services(
    app="plans/aura_base/app",
    vision="plans/aura_base/vision",
    interaction="plans/aura_base/interaction",
    resonance_pc_city_shop_data="resonance_pc_city_shop_data",
)
def resonance_pc_execute_rubbish_recycling_from_city_panel(
    city_name: str,
    location_file_path: str = DEFAULT_LOCATION_FILE_PATH,
    app: Any = None,
    vision: Any = None,
    resonance_pc_city_shop_data: ResonancePcCityShopDataService | None = None,
    interaction=None,
) -> Dict[str, Any]:
    return execute_rubbish_recycling_from_city_panel(
        city_name=city_name, location_file_path=location_file_path,
        app=app, vision=vision, resonance_pc_city_shop_data=resonance_pc_city_shop_data,
        check_cancelled=_check_cancelled, interaction=interaction,
    )
