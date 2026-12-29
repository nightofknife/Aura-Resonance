"""The automatic workflow has no business settings. Legacy visits remain separate."""
from packages.aura_core.api import action_info, requires_services
from packages.aura_core.context.execution import ExecutionContext
from packages.aura_core.engine import ExecutionEngine
from packages.aura_core.observability.logging.core_logger import current_cid
from packages.aura_core.utils.exceptions import StopTaskException


@action_info(name="resonance_pc.auto_prison_management", public=True, read_only=False,
             description="只用桥接按角色进度自主升级整顿中心，满级后在当前疲劳内优化净收益。")
@requires_services(bridge="resonance_pc_input_bridge", persistent_data="core/persistent_data",
                   event_bus="core/event_bus")
async def auto_prison_management(engine: ExecutionEngine = None, context: ExecutionContext = None,
                                 bridge=None, persistent_data=None, event_bus=None):
    from ..services.prison.workflow import AutoRun

    cid = context.data.get("cid") if context is not None else current_cid()
    run = AutoRun(bridge, persistent_data, engine.bind_execution(context), bus=event_bus, cid=str(cid or ""))
    result = await run.run()
    if not result["continue_workflow"]:
        sink = getattr(engine, "root_context", None) or context
        sink.data["prison_management_result"] = result
        raise StopTaskException("整顿中心自动经营已暂停。" + result["reason"], success=False,
                                details={"prison_management": result})
    return result
