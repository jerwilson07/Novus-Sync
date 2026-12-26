"""15-minute WOM roster guard with delayed, evidence-backed role removal."""
import asyncio
import datetime as dt
import logging
import sqlite3
from contextlib import closing
from urllib.parse import quote

import discord
from discord.ext import commands,tasks
from common import WOM_API_KEY, has_non_clan_role
from novus_roles import GUILD_ID
from tenure_history import store_group_activity
from departure_guard import (
    CLAN_ROLE_IDS, PROTECTED_STAFF_IDS, initialize, clear, roster_index,
    missing_accounts, departure_events, signature_for, observe, possible_rename, key,
    paired_rename_possible, observe_absence, mark_uncertainty_alerted, clear_confirmation, has_departure_roles,
)

logger = logging.getLogger("WOMBot")
GROUP_ID = 25802
BASE = "https://api.wiseoldman.net/v2"

class ClanDepartureCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.last_roster_ids = None
        self.grace_cursor=0
        self.reconcile.start()

    def cog_unload(self):
        self.reconcile.cancel()

    async def get(self, path, params=None):
        # Bound request rate, including when the WOM API key is unavailable.
        await asyncio.sleep(0.65 if WOM_API_KEY else 3.1)
        headers = {"User-Agent":"NovusRoleSync/1.0"}
        if WOM_API_KEY:
            headers["x-api-key"] = WOM_API_KEY
        try:
            async with self.bot.http_session.get(BASE+path, headers=headers,
                                                 params=params, timeout=20) as response:
                if response.status == 200:
                    return await response.json()
                logger.warning("Novus departure WOM request deferred path=%s status=%s", path, response.status)
        except Exception:
            logger.warning("Novus departure verification WOM request unavailable")
        return None

    @staticmethod
    def accounts(cursor, guild_id, discord_id):
        return cursor.execute("""SELECT rsn,wom_id FROM links WHERE guild_id=? AND discord_id=?
            UNION ALL SELECT rsn,wom_id FROM alt_links WHERE guild_id=? AND discord_id=?""",
            (guild_id,discord_id,guild_id,discord_id)).fetchall()

    async def recover_staff_confirmed_departure_link(self, guild_id, roster):
        # Staff confirmed this former member and explicitly linked the RSN.
        # Resolve the missing ID only for that exact saved primary; never
        # infer identity from a Discord nickname or transfer a claimed ID.
        did, rsn = 754985408470712321, "amadeuspvm"
        with closing(sqlite3.connect("wom_multi.db")) as conn:
            c = conn.cursor()
            rows = self.accounts(c,guild_id,did)
        if rows != [(rsn,None)]:
            return
        player = await self.get(f"/players/{quote(rsn,safe='')}")
        if not isinstance(player,dict) or type(player.get("id")) is not int or key(player.get("username")) != key(rsn):
            logger.info("Novus Amadeuspvm departure recovery deferred: exact WOM identity unavailable")
            return
        pid = player["id"]
        if pid in roster or any(key(row["player"].get("username")) == key(rsn) for row in roster.values()):
            return
        events = await self.get(f"/groups/{GROUP_ID}/activity", {"limit":50,"offset":0})
        if not isinstance(events,list) or not all(isinstance(e,dict) for e in events):
            return
        with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
            c = conn.cursor()
            store_group_activity(c,guild_id,GROUP_ID,events)
            if not departure_events(c,guild_id,GROUP_ID,{pid},dt.datetime.now(dt.timezone.utc)):
                logger.info("Novus Amadeuspvm departure recovery deferred: no documented leave pid=%s",pid)
                return
            if self.accounts(c,guild_id,did) != [(rsn,None)]:
                return
            if c.execute("""SELECT 1 FROM links WHERE guild_id=? AND wom_id=?
                         UNION ALL SELECT 1 FROM alt_links WHERE guild_id=? AND wom_id=?""",
                         (guild_id,pid,guild_id,pid)).fetchone():
                logger.warning("Novus Amadeuspvm departure recovery deferred: WOM ID already claimed")
                return
            changed = c.execute("""UPDATE links SET wom_id=? WHERE guild_id=? AND discord_id=?
                                AND rsn=? AND wom_id IS NULL""",(pid,guild_id,did,rsn)).rowcount
            if changed:
                logger.info("Novus Amadeuspvm departure recovery linked stable WOM ID=%s discord=%s",pid,did)

    async def confirm_account(self, pid, names, roster, *, final=False):
        # Query the durable ID instead of assuming a missing old RSN is a departure.
        player = await self.get(f"/players/id/{pid}")
        if not isinstance(player,dict) or player.get("id") != pid or not key(player.get("username")):
            logger.info("Novus departure check deferred pid=%s reason=stable_player_lookup_unverified",pid)
            return False
        current = player["username"]
        names = set(names) | {key(current)}
        if any(key(row["player"].get("username")) in names for row in roster.values()):
            logger.info("Novus departure check deferred pid=%s reason=linked_name_present_in_roster",pid)
            return False
        # Search both saved and current names; pending name changes can be
        # attached to a provisional player ID before WOM merges the profiles.
        for name in sorted(names):
            changes = await self.get("/names", {"username":name,"limit":50})
            if possible_rename(changes,pid,names,roster):
                logger.info("Novus departure check deferred pid=%s reason=%s",pid,
                            "name_history_unverified" if not isinstance(changes,list) or len(changes)>=50 or any(not isinstance(row,dict) for row in changes) else "possible_rename")
                return False
        if final:
            groups = await self.get(f"/players/{quote(current,safe='')}/groups", {"limit":50})
            if not isinstance(groups,list) or len(groups) >= 50:
                return False
            for row in groups:
                if not isinstance(row,dict) or row.get("playerId") != pid or type(row.get("groupId")) is not int:
                    return False
                if row["groupId"] == GROUP_ID:
                    return False
        return True

    async def uncertainty_notice(self, guild, did, reason, due):
        if not due:
            return
        # Unconfirmed absences are internal diagnostics, not staff notifications.
        logger.info("Novus departure review discord=%s reason=%s unverified after 4h; roles retained", did, reason)
        with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
            mark_uncertainty_alerted(conn.cursor(),guild.id,did)

    @tasks.loop(minutes=15)
    async def reconcile(self):
        await self.bot.wait_until_ready()
        try:
            await self.run_pass()
        except Exception:
            logger.exception("Novus clan departure guard pass failed")
            # Interrupted verification cannot authorize removal; retain the escalation clock.
            with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                clear_confirmation(conn.cursor(),GUILD_ID)


    async def recheck_expired_grace(self, sync, guild, roster):
        # Recheck at most one due member per pass, round-robin, without roles.
        # A former member may no longer hold a clan role or be in Discord.
        from cp_rejoin_evidence import grace_due, record_grace_verification, parse_timestamp
        now=dt.datetime.now(dt.timezone.utc)
        with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
            c=conn.cursor()
            due=[(r,self.accounts(c,guild.id,r[0])) for r in grace_due(c,now=now)]
        due=[(r,a) for r,a in due if missing_accounts(a,roster) is not None]
        if not due:
            return
        cursor=getattr(self,"grace_cursor",0)
        receipt,accounts=next(((r,a) for r,a in due if r[0]>cursor),due[0])
        self.grace_cursor=receipt[0]
        left=parse_timestamp(receipt[2])
        for pid in sorted(missing_accounts(accounts,roster)):
            names={key(name) for name,p in accounts if p==pid}
            if not await self.confirm_account(pid,names,roster,final=True):
                return
        pages=[]
        for offset in (0,50,100,150):
            page=await self.get(f"/groups/{GROUP_ID}/activity",{"limit":50,"offset":offset})
            if not isinstance(page,list) or not page or not all(isinstance(e,dict) for e in page):
                return
            pages.append(page)
            boundary=parse_timestamp(page[-1].get("createdAt"))
            if boundary is None:
                return
            if boundary<=left:
                break
            if len(page)<50:
                return
        # Verify the newest page did not move while fetching offsets.
        first=await self.get(f"/groups/{GROUP_ID}/activity",{"limit":50,"offset":0})
        if first!=pages[0]:
            return
        group,_=await sync.get_wom_group(GROUP_ID)
        latest=roster_index(group,GROUP_ID)
        if latest is None:
            return
        with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
            result=record_grace_verification(conn.cursor(),receipt,accounts,latest,pages,
                                             now=dt.datetime.now(dt.timezone.utc))
        if result=="captured":
            logger.info("CP first-departure grace expiry evidence captured")

    async def run_pass(self):
        guild = self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        sync = self.bot.get_cog("TasksCog")
        if sync is None:
            return
        with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
            c = conn.cursor()
            initialize(c)
            config = c.execute("SELECT group_id FROM guild_configs WHERE guild_id=?", (guild.id,)).fetchone()
            if config != (GROUP_ID,):
                clear(c,guild.id)
                return
        group,status = await sync.get_wom_group(GROUP_ID)
        roster = roster_index(group,GROUP_ID)
        if roster is None:
            with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                clear_confirmation(conn.cursor(),guild.id)
            logger.warning("Novus departure guard skipped: incomplete WOM roster (%s)",status)
            return
        if not guild.chunked:
            await guild.chunk()
        ids = set(roster)
        if self.last_roster_ids is not None:
            added = ids-self.last_roster_ids
            if added:
                logger.info("Novus WOM roster detected %s newly present account IDs; staff approval unchanged",len(added))
        self.last_roster_ids = ids
        await self.recover_staff_confirmed_departure_link(guild.id, roster)
        try:
            await self.recheck_expired_grace(sync,guild,roster)
        except Exception:
            logger.exception("CP first-departure grace verification withheld; legacy handling unchanged")
        # No player-specific requests for present members. Staff approval is
        # still required for new/rejoining members who have no Member role.
        candidates = []
        unresolved = []
        unlinked = []
        seen_at = dt.datetime.now(dt.timezone.utc)
        roster_names = {key(row["player"].get("username")) for row in roster.values()}
        with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
            c = conn.cursor()
            for member in guild.members:
                roles = {role.id for role in member.roles}
                if member.bot or has_non_clan_role(member) or not has_departure_roles(roles):
                    clear(c,guild.id,member.id)
                    continue
                accounts = self.accounts(c,guild.id,member.id)
                if not accounts or any(not key(name) for name,pid in accounts):
                    unlinked.append(member.id)
                    clear(c,guild.id,member.id)
                    continue
                if any(pid in roster or key(name) in roster_names for name,pid in accounts):
                    clear(c,guild.id,member.id)
                    continue
                absence_ready, alert_due = observe_absence(c,guild.id,member.id,accounts,seen_at)
                absent = missing_accounts(accounts,roster)
                if absent is None:
                    clear_confirmation(c,guild.id,member.id)
                    unresolved.append((member.id,alert_due))
                    continue
                candidates.append((member.id,accounts,absent,absence_ready,alert_due))
        audit = (tuple(sorted(unlinked)), tuple(sorted(did for did,_ in unresolved)),
                 tuple(sorted(row[0] for row in candidates)))
        if audit != getattr(self, '_departure_audit_signature', None):
            self._departure_audit_signature = audit
            logger.info('Novus former-member role audit: unlinked=%s uncertain=%s candidates=%s', *audit)
        for did,due in unresolved:
            await self.uncertainty_notice(guild,did,"WOM identity not confirmed",due)
        if not candidates:
            return
        # New left/join events are fetched separately from the slower historic
        # backfill. A missing roster row is never itself a departure event.
        events = await self.get(f"/groups/{GROUP_ID}/activity", {"limit":50,"offset":0})
        if not isinstance(events,list) or not all(isinstance(e,dict) for e in events):
            with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                clear_confirmation(conn.cursor(),guild.id)
            for did,_,_,_,due in candidates:
                await self.uncertainty_notice(guild,did,"WOM activity unavailable",due)
            return
        with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
            store_group_activity(conn.cursor(),guild.id,GROUP_ID,events)
        now = dt.datetime.now(dt.timezone.utc)
        removed = deferred = 0
        for did,accounts,absent,absence_ready,alert_due in candidates:
            with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                c = conn.cursor()
                evidence = departure_events(c,guild.id,GROUP_ID,absent,now)
                linked_ids = {row[0] for row in c.execute(
                    "SELECT wom_id FROM links WHERE guild_id=? UNION SELECT wom_id FROM alt_links WHERE guild_id=?",
                    (guild.id,guild.id)).fetchall() if row[0] is not None}
                rename_pair = bool(evidence and paired_rename_possible(c,guild.id,GROUP_ID,evidence,roster,linked_ids))
                if not evidence or rename_pair:
                    logger.info("Novus departure deferred discord=%s linked_rsns=%s wom_ids=%s reason=%s",
                                did,[name for name,_ in accounts],sorted(absent),
                                "possible_paired_rename" if rename_pair else "no_confirmed_latest_leave_event")
                    clear_confirmation(c,guild.id,did)
            if not evidence or rename_pair:
                await self.uncertainty_notice(guild,did,
                    "Possible name change" if rename_pair else "Departure event not confirmed",alert_due)
                deferred += 1
                continue
            # Recheck possible renames every pass, including pending requests.
            verified = True
            for pid in sorted(absent):
                names = {key(name) for name,ident in accounts if ident == pid}
                if not await self.confirm_account(pid,names,roster):
                    verified = False
                    break
            if not verified:
                with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                    clear_confirmation(conn.cursor(),guild.id,did)
                await self.uncertainty_notice(guild,did,"Identity or name-change verification incomplete",alert_due)
                deferred += 1
                continue
            sig = signature_for(evidence)
            with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                ready = observe(conn.cursor(),guild.id,did,sig,now,absence_ready=absence_ready)
            if not ready:
                logger.info("Novus departure awaiting grace discord=%s linked_rsns=%s",did,[name for name,_ in accounts])
                continue
            # Refresh all evidence immediately before a destructive Discord edit.
            fresh,_ = await sync.get_wom_group(GROUP_ID)
            latest = roster_index(fresh,GROUP_ID)
            if latest is None or missing_accounts(accounts,latest) != absent:
                with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                    if latest is None:
                        clear_confirmation(conn.cursor(),guild.id,did)
                    else:
                        clear(conn.cursor(),guild.id,did)
                if latest is None:
                    await self.uncertainty_notice(guild,did,"Final WOM roster unavailable",alert_due)
                continue
            for pid in sorted(absent):
                names = {key(name) for name,ident in accounts if ident == pid}
                if not await self.confirm_account(pid,names,latest,final=True):
                    verified = False
                    break
            if not verified:
                with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                    clear_confirmation(conn.cursor(),guild.id,did)
                await self.uncertainty_notice(guild,did,"Final identity or group check incomplete",alert_due)
                continue
            recent = await self.get(f"/groups/{GROUP_ID}/activity", {"limit":50,"offset":0})
            if not isinstance(recent,list) or not all(isinstance(e,dict) for e in recent):
                with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                    clear_confirmation(conn.cursor(),guild.id,did)
                await self.uncertainty_notice(guild,did,"Final WOM activity unavailable",alert_due)
                continue
            with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                c = conn.cursor()
                store_group_activity(c,guild.id,GROUP_ID,recent)
                last_evidence = departure_events(c,guild.id,GROUP_ID,absent,dt.datetime.now(dt.timezone.utc))
                linked_ids = {row[0] for row in c.execute(
                    "SELECT wom_id FROM links WHERE guild_id=? UNION SELECT wom_id FROM alt_links WHERE guild_id=?",
                    (guild.id,guild.id)).fetchall() if row[0] is not None}
                if not last_evidence or signature_for(last_evidence) != sig or paired_rename_possible(
                        c,guild.id,GROUP_ID,last_evidence,latest,linked_ids):
                    clear(c,guild.id,did)
                    continue
            try:
                member = await guild.fetch_member(did)
            except discord.HTTPException:
                continue
            with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                c = conn.cursor()
                if set(self.accounts(c,guild.id,did)) != set(accounts):
                    clear(c,guild.id,did)
                    continue
            role_ids = {role.id for role in member.roles}
            if member.bot or has_non_clan_role(member) or not has_departure_roles(role_ids):
                with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                    clear(conn.cursor(),guild.id,did)
                continue
            # The final guard verified the departure and its name history.
            # Keep an independent tenure receipt even when staff roles are protected.
            try:
                from tenure_reconciliation import record_confirmed_tenure_departure
                with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                    recorded = record_confirmed_tenure_departure(
                        conn.cursor(), guild.id, GROUP_ID, did, accounts, last_evidence,
                        now=dt.datetime.now(dt.timezone.utc),
                    )
                if recorded:
                    logger.info("Novus verified tenure departure discord=%s accounts=%s", did, recorded)
            except Exception:
                logger.exception("Novus tenure departure receipt deferred; existing safeguards unchanged")
            # Archive the final verified member-wide departure independently
            # of role removal, including protected staff. Keep CP disabled.
            try:
                from cp_rejoin_evidence import record_confirmed_departure
                with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                    outcome = record_confirmed_departure(
                        conn.cursor(), member, accounts, last_evidence,
                        now=dt.datetime.now(dt.timezone.utc),
                    )
                if outcome != "duplicate":
                    logger.info("CP verified departure evidence outcome=%s", outcome)
            except Exception:
                logger.exception("CP verified departure evidence withheld; legacy role handling unchanged")
            if member.id == guild.owner_id or member.guild_permissions.administrator or role_ids.intersection(PROTECTED_STAFF_IDS):
                # Elevated roles need human review; alert once per departure.
                with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                    c = conn.cursor()
                    row = c.execute("SELECT signature FROM clan_departure_review WHERE guild_id=? AND discord_id=?",
                                    (guild.id,did)).fetchone()
                    if row and row[0] == sig:
                        continue
                    c.execute("INSERT OR REPLACE INTO clan_departure_review VALUES(?,?,?)",(guild.id,did,sig))
                logger.warning("Novus confirmed WOM absence discord=%s has elevated roles; staff review required, no roles removed", did)
                continue
            roles = [role for role in member.roles if role.id in CLAN_ROLE_IDS]
            if not roles:
                continue
            if guild.me is None or any(role.managed or role >= guild.me.top_role for role in roles):
                logger.warning("Novus confirmed departure blocked by role hierarchy discord=%s",did)
                continue
            try:
                await member.remove_roles(*roles,reason="Novus verified clan departure after 5.5h repeated WOM and name-change checks")
                updated = await guild.fetch_member(did)
            except discord.HTTPException:
                logger.exception("Novus departure role removal failed discord=%s",did)
                continue
            if any(role.id in CLAN_ROLE_IDS for role in updated.roles):
                logger.warning("Novus departure role removal incomplete discord=%s",did)
                continue
            with closing(sqlite3.connect("wom_multi.db")) as conn,conn:
                clear(conn.cursor(),guild.id,did)
            removed += 1
            logger.info("Novus confirmed clan departure discord=%s; clan roles removed, verified and personal ping roles retained", did)
        logger.info("Novus departure guard candidates=%s deferred=%s removed=%s",len(candidates),deferred,removed)

async def setup(bot):
    await bot.add_cog(ClanDepartureCog(bot))
