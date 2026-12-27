"""Launch-only role ownership switch. No change with the default setting."""
import os
NOVUS_GUILD_ID=1532817291048124466

def role_owner(env=None):
    env=os.environ if env is None else env
    value=env.get("CP_TENURE_ROLE_OWNER","sync")
    return value if value in ("sync","apex") else "hold"

def legacy_tenure_writes(guild_id,env=None):
    return guild_id!=NOVUS_GUILD_ID or role_owner(env)=="sync"
