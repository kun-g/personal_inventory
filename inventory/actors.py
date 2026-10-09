"""Legacy visible actor formatting. Structured actor columns are authoritative."""


def reason_for_actor(reason, actor):
    if actor == 'mcp' and not reason.startswith('[agent] '):
        return '[agent] ' + reason
    return reason
