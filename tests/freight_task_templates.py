from jinja2.nativetypes import NativeEnvironment


def render_run_params(spec, inputs, *, carriage_snapshot=None):
    """Render the run step with its declared upstream preflight output."""
    nodes = {}
    if "preflight" in spec["steps"]:
        nodes["preflight"] = {"output": {"ok": True, "carriage_snapshot": carriage_snapshot}}
    env = NativeEnvironment()
    return {key: env.from_string(template).render(inputs=inputs, nodes=nodes)
            for key, template in spec["steps"]["run"]["params"].items()}
