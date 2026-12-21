"""Durable, conservative member-wide rejoin evidence, independent of scoring.

Capture is safe in legacy mode. Only an authenticated, separately enabled reader
can export completed episodes. No CP or Discord roles are changed here.
"""
import datetime as dt
import json
from collections import Counter, defaultdict
from tenure_history import REJOIN_POLICY_EFFECTIVE, parse_timestamp
from novus_roles import GUILD_ID, ROLE_IDS

GROUP_ID = 25802
UTC = dt.timezone.utc

def stamp(value):
    return value.astimezone(UTC).isoformat(timespec="microseconds")

def initialize(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS cp_rejoin_link_generation (
        discord_id INTEGER PRIMARY KEY, generation INTEGER NOT NULL)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS cp_rejoin_owner_binding (
        discord_id INTEGER PRIMARY KEY, wom_id INTEGER NOT NULL, generation INTEGER NOT NULL,
        account_set TEXT NOT NULL, observed_at TEXT NOT NULL)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS cp_member_rejoin_evidence (
        discord_id INTEGER NOT NULL, wom_id INTEGER NOT NULL, departed_at TEXT NOT NULL,
        rejoined_at TEXT NOT NULL, evidence_ref TEXT NOT NULL,
        PRIMARY KEY(discord_id,departed_at))""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS cp_rejoin_evidence_holds (
        discord_id INTEGER PRIMARY KEY, reason TEXT NOT NULL, observed_at TEXT NOT NULL)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS cp_rejoin_capture_state (
        id INTEGER PRIMARY KEY CHECK(id=1), captured_at TEXT NOT NULL)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS cp_verified_member_departures (
        discord_id INTEGER NOT NULL, wom_id INTEGER NOT NULL, departed_at TEXT NOT NULL,
        verified_at TEXT NOT NULL, generation INTEGER NOT NULL, account_set TEXT NOT NULL,
        account_events TEXT NOT NULL, evidence_ref TEXT NOT NULL,
        PRIMARY KEY(discord_id, departed_at))""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS cp_departure_grace_verifications (
        discord_id INTEGER NOT NULL, departed_at TEXT NOT NULL, verified_at TEXT NOT NULL,
        PRIMARY KEY(discord_id,departed_at))""")
    # Observe identity/link mutations, not RSN spelling updates. Generation
    # changes invalidate prior ownership baselines even if links later revert.
    for table in ("links","alt_links"):
        for op,side in (("INSERT","NEW"),("DELETE","OLD")):
            cursor.execute(f"""CREATE TRIGGER IF NOT EXISTS cp_rejoin_{table}_{op.lower()}
                AFTER {op} ON {table} WHEN {side}.guild_id={GUILD_ID}
                AND {side}.discord_id IS NOT NULL BEGIN
                INSERT INTO cp_rejoin_link_generation VALUES ({side}.discord_id,1)
                ON CONFLICT(discord_id) DO UPDATE SET generation=generation+1; END""")
        cursor.execute(f"""CREATE TRIGGER IF NOT EXISTS cp_rejoin_{table}_update
            AFTER UPDATE ON {table} WHEN
            (OLD.guild_id={GUILD_ID} OR NEW.guild_id={GUILD_ID}) AND
            (OLD.wom_id IS NOT NEW.wom_id OR OLD.discord_id IS NOT NEW.discord_id
             OR OLD.guild_id IS NOT NEW.guild_id) BEGIN
            INSERT INTO cp_rejoin_link_generation SELECT OLD.discord_id,1
              WHERE OLD.guild_id={GUILD_ID} AND OLD.discord_id IS NOT NULL
              ON CONFLICT(discord_id) DO UPDATE SET generation=generation+1;
            INSERT INTO cp_rejoin_link_generation SELECT NEW.discord_id,1
              WHERE NEW.guild_id={GUILD_ID} AND NEW.discord_id IS NOT NULL
              ON CONFLICT(discord_id) DO UPDATE SET generation=generation+1; END""")

def positive(value):
    return type(value) is int and 0 < value <= 2**63-1

def record_confirmed_departure(cursor, member, accounts, events, *, now):
    """Archive the final guard's independently confirmed member-wide absence.

    Only a prior ownership binding, unchanged link generation, unique stable
    IDs, and a complete final leave-event set may produce a receipt. This is
    internal evidence only; it never awards/resets CP or changes Discord roles.
    """
    did = getattr(member, "id", None)
    roles = {role.id for role in member.roles}
    if (getattr(getattr(member, "guild", None), "id", None) != GUILD_ID
            or not positive(did) or member.bot or ROLE_IDS["verified"] not in roles
            or ROLE_IDS["clan friend"] in roles
            or ((ROLE_IDS["member"] in roles) == (ROLE_IDS["trial member"] in roles))
            or now.tzinfo is None or now < REJOIN_POLICY_EFFECTIVE):
        return "held"
    initialize(cursor)
    ids = [wid for _, wid in accounts]
    if not ids or not all(positive(wid) for wid in ids) or len(ids) != len(set(ids)):
        return "held"
    if not isinstance(events, dict) or set(events) != set(ids):
        return "held"
    if any(not isinstance(left, dt.datetime) or left.tzinfo is None
           or left > now for left in events.values()):
        return "held"
    departed = max(events.values())
    if departed < REJOIN_POLICY_EFFECTIVE:
        return "held"
    primary = cursor.execute("SELECT wom_id FROM links WHERE guild_id=? AND discord_id=?",
                             (GUILD_ID, did)).fetchall()
    if len(primary) != 1 or primary[0][0] not in ids:
        return "held"
    wid = primary[0][0]
    linked = cursor.execute("""SELECT wom_id FROM links WHERE guild_id=? AND discord_id=?
        UNION ALL SELECT wom_id FROM alt_links WHERE guild_id=? AND discord_id=?""",
        (GUILD_ID, did, GUILD_ID, did)).fetchall()
    if sorted(row[0] for row in linked if positive(row[0])) != sorted(ids) or len(linked) != len(ids):
        return "held"
    for account_id in ids:
        owners = cursor.execute("""SELECT discord_id FROM links WHERE guild_id=? AND wom_id=?
            UNION ALL SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?""",
            (GUILD_ID, account_id, GUILD_ID, account_id)).fetchall()
        if owners != [(did,)]:
            return "held"
    generation = cursor.execute("SELECT generation FROM cp_rejoin_link_generation WHERE discord_id=?",
                                (did,)).fetchone()
    gen = generation[0] if generation else 0
    signature = json.dumps(sorted(ids), separators=(",", ":"))
    binding = cursor.execute("""SELECT wom_id,generation,account_set,observed_at
        FROM cp_rejoin_owner_binding WHERE discord_id=?""", (did,)).fetchone()
    if not binding or tuple(binding[:3]) != (wid, gen, signature):
        return "held"
    baseline = parse_timestamp(binding[3])
    if baseline is None or baseline >= departed:
        return "held"
    # The member must have been observed in the clan before the last account
    # departed. Earlier alt-only exits are not mistaken for member exits.
    serialized = json.dumps([[pid, stamp(left)] for pid, left in sorted(events.items())],
                            separators=(",", ":"))
    left = stamp(departed)
    proof = f"sync:wom-departure:{GUILD_ID}:{did}:{wid}:{left}"
    existing = cursor.execute("""SELECT wom_id,generation,account_set,account_events,evidence_ref
        FROM cp_verified_member_departures WHERE discord_id=? AND departed_at=?""",
        (did, left)).fetchone()
    expected = (wid, gen, signature, serialized, proof)
    if existing:
        return "duplicate" if tuple(existing) == expected else "held"
    if cursor.execute("""SELECT 1 FROM cp_verified_member_departures
        WHERE wom_id=? AND departed_at=? AND discord_id<>?""", (wid, left, did)).fetchone():
        return "held"
    cursor.execute("INSERT INTO cp_verified_member_departures VALUES (?,?,?,?,?,?,?,?)",
                   (did, wid, left, stamp(now), gen, signature, serialized, proof))
    return "captured"



def grace_due(cursor, *, now):
    """Only an unmatched first departure may need a grace-expiry recheck."""
    initialize(cursor)
    rows=cursor.execute("""SELECT d.discord_id,d.wom_id,d.departed_at,d.verified_at,
        d.generation,d.account_set,d.account_events FROM cp_verified_member_departures d
        WHERE NOT EXISTS (SELECT 1 FROM cp_departure_grace_verifications g
            WHERE g.discord_id=d.discord_id AND g.departed_at=d.departed_at)
        AND NOT EXISTS (SELECT 1 FROM cp_member_rejoin_evidence e WHERE e.discord_id=d.discord_id)
        AND NOT EXISTS (SELECT 1 FROM cp_rejoin_evidence_holds h WHERE h.discord_id=d.discord_id)
        AND NOT EXISTS (SELECT 1 FROM cp_verified_member_departures other
            WHERE other.discord_id=d.discord_id AND other.departed_at<>d.departed_at)
        ORDER BY d.discord_id LIMIT 1001""").fetchall()
    if len(rows)>1000:
        raise ValueError("Grace evidence exceeds bounded review scope")
    return [tuple(r) for r in rows if parse_timestamp(r[2]) is not None
            and parse_timestamp(r[3]) is not None
            and parse_timestamp(r[3])-parse_timestamp(r[2])<=dt.timedelta(hours=48)
            and now-parse_timestamp(r[2])>dt.timedelta(hours=48)]

def complete_activity_window(pages, left, *, now):
    """Validate a bounded, contiguous newest-first activity read to the exit.

    The caller must ensure page zero was unchanged after pagination. Never
    authorize on a partial/malformed response or a missing time boundary.
    """
    if not isinstance(pages,list) or not 1<=len(pages)<=4:
        return None
    previous=None
    seen=set()
    result=[]
    for index,page in enumerate(pages):
        if not isinstance(page,list) or not 1<=len(page)<=50 or (index<len(pages)-1 and len(page)!=50):
            return None
        for event in page:
            if not isinstance(event,dict) or event.get("groupId")!=GROUP_ID:
                return None
            at=parse_timestamp(event.get("createdAt"))
            kind=event.get("type")
            player=event.get("playerId")
            if player is None and isinstance(event.get("player"),dict):
                player=event["player"].get("id")
            if (at is None or at>now or (previous is not None and at>previous)
                    or not isinstance(kind,str) or (player is not None and not positive(player))
                    or (kind in ("joined","left","changed_role") and not positive(player))):
                return None
            identity=(player,kind,at)
            if identity in seen:
                return None
            seen.add(identity)
            previous=at
            result.append((player,kind,at))
    if previous is None or previous>left:
        return None
    return result

def record_grace_verification(cursor, receipt, accounts, roster, pages, *, now):
    """Persist one independent post-grace absence attestation, never CP."""
    from departure_guard import missing_accounts, departure_events, paired_rename_possible
    from tenure_history import store_group_activity
    if receipt not in grace_due(cursor,now=now):
        return "held"
    did,wid,left_s,_,gen,signature,serialized=receipt
    left=parse_timestamp(left_s)
    ids=json.loads(signature)
    window=complete_activity_window(pages,left,now=now)
    if (missing_accounts(accounts,roster)!=set(ids) or len(accounts)!=len(ids) or window is None):
        return "held"
    expected=json.loads(serialized)
    if not any(p in ids and kind=="left" and at==left for p,kind,at in window):
        return "held"
    if any(p in ids and kind in ("joined","left","changed_role") and
           (at>left or (at==left and kind!="left")) for p,kind,at in window):
        return "held"
    linked=cursor.execute("""SELECT rsn,wom_id FROM links WHERE guild_id=? AND discord_id=?
        UNION ALL SELECT rsn,wom_id FROM alt_links WHERE guild_id=? AND discord_id=?""",
        (GUILD_ID,did,GUILD_ID,did)).fetchall()
    primary=cursor.execute("SELECT wom_id FROM links WHERE guild_id=? AND discord_id=?",(GUILD_ID,did)).fetchall()
    generation=cursor.execute("SELECT generation FROM cp_rejoin_link_generation WHERE discord_id=?",(did,)).fetchone()
    binding=cursor.execute("SELECT wom_id,generation,account_set,observed_at FROM cp_rejoin_owner_binding WHERE discord_id=?",(did,)).fetchone()
    if (set(linked)!=set(accounts) or len(linked)!=len(accounts) or primary!=[(wid,)]
            or (generation[0] if generation else 0)!=gen or not binding
            or tuple(binding[:3])!=(wid,gen,signature)
            or parse_timestamp(binding[3]) is None or parse_timestamp(binding[3])>=left):
        return "held"
    for pid in ids:
        owners=cursor.execute("""SELECT discord_id FROM links WHERE guild_id=? AND wom_id=?
            UNION ALL SELECT discord_id FROM alt_links WHERE guild_id=? AND wom_id=?""",
            (GUILD_ID,pid,GUILD_ID,pid)).fetchall()
        if owners!=[(did,)]:
            return "held"
        for (last_seen,) in cursor.execute("SELECT last_seen_at FROM tenure_observed WHERE guild_id=? AND group_id=? AND player_id=?",
                                          (GUILD_ID,GROUP_ID,pid)):
            if parse_timestamp(last_seen) is None or parse_timestamp(last_seen)>left:
                return "held"
    for page in pages:
        store_group_activity(cursor,GUILD_ID,GROUP_ID,page)
    events=departure_events(cursor,GUILD_ID,GROUP_ID,set(ids),now)
    linked_ids={r[0] for r in cursor.execute("SELECT wom_id FROM links WHERE guild_id=? UNION SELECT wom_id FROM alt_links WHERE guild_id=?",(GUILD_ID,GUILD_ID)) if r[0] is not None}
    if (not events or [[p,stamp(at)] for p,at in sorted(events.items())]!=expected
            or paired_rename_possible(cursor,GUILD_ID,GROUP_ID,events,roster,linked_ids)):
        return "held"
    cursor.execute("INSERT INTO cp_departure_grace_verifications VALUES (?,?,?)",(did,left_s,stamp(now)))
    return "captured"

def member_gaps(cursor, ids, history):
    """Intersect independently proven account absences.

    A member-wide absence begins when the last linked account leaves and ends
    when any returns. A nonoverlapping account-only gap can be dismissed only
    when another linked account has documented continuous in-game service
    covering that whole gap. Otherwise hold the whole owner history.
    """
    accounts=[history.get(wid,[]) for wid in ids]
    if any(any(b[0]<=a[1] for a,b in zip(rows,rows[1:])) for rows in accounts):
        raise ValueError("Overlapping account history")
    if len(ids)==1:
        return list(accounts[0])
    result=list(accounts[0])
    for gaps in accounts[1:]:
        both=[]
        i=j=0
        while i<len(result) and j<len(gaps):
            left=max(result[i][0],gaps[j][0])
            joined=min(result[i][1],gaps[j][1])
            if left<joined:
                both.append((left,joined))
            if result[i][1]<=gaps[j][1]:
                i+=1
            else:
                j+=1
        result=both
    # A proven interval in another account prevents an alt-only exit being
    # mistaken for a member departure. Use observed in-game starts and readback
    # through the entire gap, never a mere roster absence or a username.
    observed=defaultdict(list)
    for wid,start,last,closed in cursor.execute("""SELECT player_id,joined_at,last_seen_at,closed_at
        FROM tenure_observed WHERE guild_id=? AND group_id=?""",(GUILD_ID,GROUP_ID)):
        if wid not in ids:
            continue
        l,r=parse_timestamp(start),parse_timestamp(closed or last)
        if l is not None and r is not None and l<=r:
            observed[wid].append((l,r))
    for wid,gaps in zip(ids,accounts):
        for left,joined in gaps:
            if any(left<=l<r<=joined for l,r in result):
                continue
            if not any(l<=left<joined<=r for other in ids if other!=wid
                       and not any(a<joined and left<b for a,b in history.get(other,[]))
                       for l,r in observed[other]):
                raise ValueError("Unresolved multi-account absence")
    return result

def capture(cursor, guild, group, *, now=None):
    """Establish pre-departure link ownership; retain only independently proven intervals.

    All linked IDs (including inactive alts) participate in the ownership check.
    Ambiguous historical ownership or incomplete multi-account evidence is held,
    not inferred from current membership. A prior confirmed episode survives re-linking.
    """
    from departure_guard import roster_index
    if guild.id!=GUILD_ID or not guild.chunked or roster_index(group,GROUP_ID) is None:
        return {"captured":0,"held":0}
    now=now or dt.datetime.now(UTC)
    if now.tzinfo is None or now<REJOIN_POLICY_EFFECTIVE:
        raise ValueError("Invalid rejoin capture time")
    initialize(cursor)
    at=stamp(now)
    primary=cursor.execute("SELECT discord_id,wom_id FROM links WHERE guild_id=?",(GUILD_ID,)).fetchall()
    alts=cursor.execute("SELECT discord_id,wom_id FROM alt_links WHERE guild_id=?",(GUILD_ID,)).fetchall()
    by_owner=defaultdict(list)
    for did,wid in primary+alts:
        by_owner[did].append(wid)
    counts=Counter(wid for _,wid in primary+alts if positive(wid))
    roster={row["player"]["id"] for row in group["memberships"]}
    history=defaultdict(list)
    for wid,left,joined in cursor.execute("""SELECT player_id,departure_at,rejoined_at
        FROM tenure_rejoin_episodes WHERE guild_id=? AND group_id=? ORDER BY departure_at""",(GUILD_ID,GROUP_ID)):
        l,r=parse_timestamp(left),parse_timestamp(joined)
        if l is None or r is None or not REJOIN_POLICY_EFFECTIVE<=l<r<=now:
            raise ValueError("Invalid stored rejoin evidence")
        history[wid].append((l,r))
    captured=held=0
    def hold(did,reason):
        nonlocal held
        cursor.execute("""INSERT INTO cp_rejoin_evidence_holds VALUES (?,?,?)
            ON CONFLICT(discord_id) DO UPDATE SET reason=excluded.reason,observed_at=excluded.observed_at""",
            (did,reason,at))
        held+=1
    for did,wid in primary:
        if not positive(did) or not positive(wid):
            continue
        member=guild.get_member(did)
        roles={r.id for r in member.roles} if member is not None and not member.bot else set()
        eligible=ROLE_IDS["verified"] in roles and ROLE_IDS["clan friend"] not in roles and (
            (ROLE_IDS["member"] in roles) != (ROLE_IDS["trial member"] in roles))
        ids=by_owner[did]
        if not eligible or wid not in roster:
            continue
        if not all(positive(w) and counts[w]==1 for w in ids) or len(set(ids))!=len(ids):
            if any(history.get(w) for w in ids):
                hold(did,"ambiguous_link_ownership")
            continue
        generation=cursor.execute("SELECT generation FROM cp_rejoin_link_generation WHERE discord_id=?",(did,)).fetchone()
        gen=generation[0] if generation else 0
        signature=json.dumps(sorted(ids),separators=(",",":"))
        binding=cursor.execute("""SELECT wom_id,generation,account_set,observed_at
            FROM cp_rejoin_owner_binding WHERE discord_id=?""",(did,)).fetchone()
        if binding is None or tuple(binding[:3])!=(wid,gen,signature):
            cursor.execute("""INSERT INTO cp_rejoin_owner_binding VALUES (?,?,?,?,?)
                ON CONFLICT(discord_id) DO UPDATE SET wom_id=excluded.wom_id,generation=excluded.generation,
                account_set=excluded.account_set,observed_at=excluded.observed_at""",(did,wid,gen,signature,at))
            baseline=now
        else:
            baseline=parse_timestamp(binding[3])
        prior=cursor.execute("""SELECT wom_id,departed_at,rejoined_at FROM cp_member_rejoin_evidence
            WHERE discord_id=? ORDER BY departed_at""",(did,)).fetchall()
        if any(p[0]!=wid for p in prior):
            hold(did,"primary_changed_after_receipt")
            continue
        existing={(parse_timestamp(l),parse_timestamp(r)) for _,l,r in prior}
        try:
            rows=member_gaps(cursor,ids,history)
        except ValueError:
            hold(did,"member_wide_multi_account_review")
            continue
        # Before an ownership baseline, an account-only gap cannot be
        # attributed to this member or used to consume the first grace.
        if baseline is None or any(left<baseline and not any(
                left<=old_left<old_join<=join for old_left,old_join in existing)
                for w in ids for left,join in history.get(w,[])):
            hold(did,"historical_ownership_or_episode_conflict")
            continue
        # Never silently import a later departure while an earlier one is
        # unbound, corrected, overlapping, or belongs to another owner.
        if (baseline is None or not existing <= set(rows) or
                any(left<baseline and (left,join) not in existing for left,join in rows) or
                any(b[0]<=a[1] for a,b in zip(rows,rows[1:]))):
            hold(did,"historical_ownership_or_episode_conflict")
            continue
        if prior and any(left<max(parse_timestamp(p[2]) for p in prior) and (left,join) not in existing for left,join in rows):
            hold(did,"late_earlier_episode")
            continue
        # Do not assign the same WOM episode to a different Discord owner.
        if any(cursor.execute("""SELECT 1 FROM cp_member_rejoin_evidence
            WHERE wom_id=? AND departed_at=? AND discord_id<>?""",(wid,stamp(left),did)).fetchone()
            for left,join in rows):
            hold(did,"episode_owned_by_another_member")
            continue
        for left,join in rows:
            if (left,join) in existing:
                continue
            proof=f"sync:wom-rejoin:{GUILD_ID}:{did}:{wid}:{stamp(left)}"
            cursor.execute("INSERT INTO cp_member_rejoin_evidence VALUES (?,?,?,?,?)",
                           (did,wid,stamp(left),stamp(join),proof))
            captured+=1
        cursor.execute("DELETE FROM cp_rejoin_evidence_holds WHERE discord_id=?",(did,))
    cursor.execute("""INSERT INTO cp_rejoin_capture_state VALUES (1,?)
        ON CONFLICT(id) DO UPDATE SET captured_at=excluded.captured_at""",(at,))
    return {"captured":captured,"held":held}
