import math
from sdk import (action, navigate, resource_pickup_point, workbench_point,
                 aim_at, aim_pitch, nearest_enemy, can_fire, ballistic_reachable,
                 instant_revive_cost, remote_heal_cost, hostile_plates, strike_plan,
                 drones as get_drones)

ENEMY = {"red": "blue", "blue": "red"}
OUTPOST_RED = (10.976, 11.40)
CENTRAL_RED = (10.80, 7.50)
ENEMY_CENTRAL_RED = (17.20, 7.50)
FORTRESS_RED = (21.43, 7.50)
SUPPLY_RED = (1.40, 13.00)
RESERVE = 80.0


def rf(team, x, y):
    """World point -> red-side frame (red base left)."""
    return (x, y) if team == "red" else (28.0 - x, 15.0 - y)


def wf(team, point):
    """Red-side frame -> world point."""
    return (point[0], point[1]) if team == "red" else (28.0 - point[0], 15.0 - point[1])


def total_units(robot):
    pickup = robot.get("unit_pickup") or {}
    return robot.get("carried_units", 0) + (1 if pickup.get("stage") == "carrying" else 0)


def yaw_speed(robot):
    value = robot.get("angular_velocity", 0.0)
    if isinstance(value, (list, tuple)):
        return float(value[2]) if len(value) > 2 else 0.0
    return float(value or 0.0)


def angle_diff(a, b):
    return (a - b + math.pi) % math.tau - math.pi


def dist(a, b):
    return math.hypot(a["x"] - b["x"], a["y"] - b["y"])


def drive(robot, point, heading=None, **kw):
    dx, dy = point[0] - robot["x"], point[1] - robot["y"]
    length = math.hypot(dx, dy) or 1.0
    if heading is None:
        heading = math.atan2(dy, dx)
    return action(move=(dx / length, dy / length), heading=heading, **kw)


def nav_action(robot, point, arena, **kw):
    return action(move=navigate(robot, point, arena), **kw)


def zone_of(obs, zone_id):
    return next((z for z in obs["arena"]["zones"] if z["id"] == zone_id), None)


def in_zone(obs, robot, zone_id):
    z = zone_of(obs, zone_id)
    if not z:
        return False
    poly = z.get("polygon")
    if poly:
        return sdk_point_in_polygon(robot["x"], robot["y"], poly)
    return math.hypot(robot["x"] - z["x"], robot["y"] - z["y"]) <= z.get("radius", 0.5)


def sdk_point_in_polygon(x, y, points):
    inside = False
    for a, b in zip(points, points[1:] + points[:1]):
        cross = (x - a[0]) * (b[1] - a[1]) - (y - a[1]) * (b[0] - a[0])
        if abs(cross) < 1e-8 and min(a[0], b[0]) - 1e-8 <= x <= max(a[0], b[0]) + 1e-8 and min(a[1], b[1]) - 1e-8 <= y <= max(a[1], b[1]) + 1e-8:
            return True
        if (a[1] > y) != (b[1] > y) and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]:
            inside = not inside
    return inside


# ---------------------------------------------------------------------------
# Aiming / fire control
# ---------------------------------------------------------------------------

def lead_target(robot, target):
    """Iterative lead for a moving visible enemy robot."""
    speed = 16.5 if robot.get("role") == "heavy" or robot.get("role") == "hero" else 24.6
    px, py = target["x"], target["y"]
    tt = 0.0
    for _ in range(2):
        tt = math.hypot(px - robot["x"], py - robot["y"]) / max(speed, 1.0)
        px = target["x"] + target.get("vx", 0.0) * tt
        py = target["y"] + target.get("vy", 0.0) * tt
    out = dict(target)
    out["x"], out["y"] = px, py
    return out


def aim_data(robot, target):
    yaw = aim_at(robot, target)
    pitch = aim_pitch(robot, target)
    return yaw, pitch


def aligned(robot, yaw, pitch, yaw_tol, pitch_tol):
    return abs(angle_diff(robot.get("aim", 0.0), yaw)) <= yaw_tol and abs(robot.get("pitch", 0.0) - pitch) <= pitch_tol


def visible_enemies(obs):
    return [e for e in obs["enemies"] if e.get("alive") and e.get("targetable", e.get("role") != "aerial")]


def nearest_visible(robot, obs, max_dist=14.0):
    enemies = [e for e in visible_enemies(obs) if dist(robot, e) <= max_dist]
    if not enemies:
        return None
    return min(enemies, key=lambda e: (dist(robot, e), e.get("id", "")))


def heat_ok_17(robot):
    if robot.get("overheated") or robot.get("heat_permanent_lock") or robot.get("overspeed_locked") or robot.get("overspeed_permanent_lock"):
        return False
    if robot.get("posture") == "attack" and robot.get("posture_enhanced"):
        return True
    max_heat = float(robot.get("max_heat", 0) or 0)
    return float(robot.get("heat", 0) or 0) + 20.0 <= max_heat + 1e-6


def compensated_pitch(robot, pitch):
    """Servo compensation for the small steady pitch deadband observed in practice."""
    actual = float(robot.get("pitch", pitch) or 0.0)
    bias = max(-0.07, min(0.07, 0.9 * (pitch - actual)))
    return max(-0.26, min(0.785, pitch + bias))


def apply_target_action(robot, act, target, obs, is_structure=False, kind="base"):
    """Set aim/pitch/fire on an already-built action for an infantry or sentry."""
    if target is None:
        return act
    if is_structure:
        tgt = dict(target, kind=kind)
        yaw, pitch = aim_data(robot, tgt)
        yaw_tol, pitch_tol = 0.018, 0.025
    else:
        tgt = lead_target(robot, target)
        yaw, pitch = aim_data(robot, tgt)
        yaw_tol, pitch_tol = 0.020, 0.025
    act["aim"] = yaw
    act["pitch"] = compensated_pitch(robot, pitch)
    if not aligned(robot, yaw, pitch, yaw_tol, pitch_tol):
        act["fire"] = False
        return act
    can_heat = heat_ok_17(robot)
    ready = (robot.get("ammo", 0) > 0 and not robot.get("weak") and not robot.get("overheated")
             and not robot.get("heat_permanent_lock") and not robot.get("overspeed_locked")
             and not robot.get("overspeed_permanent_lock") and not robot.get("red_card"))
    act["fire"] = bool(can_heat and ready)
    return act


# ---------------------------------------------------------------------------
# Heavy
# ---------------------------------------------------------------------------

def heavy_to_assembly(heavy, state, arena, point, team, t):
    """Drive to a reachable parking spot inside the own assembly card (red frame)."""
    rx, ry = rf(team, heavy["x"], heavy["y"])
    phase = state.get("route", "road")
    target = wf(team, point)
    if math.hypot(target[0] - heavy["x"], target[1] - heavy["y"]) < 0.27:
        state.pop("route", None)
        return action(move=(0.0, 0.0), heading=heavy.get("heading", 0.0))
    if phase == "fallback":
        bench = workbench_point(heavy, arena)
        if math.hypot(bench[0] - heavy["x"], bench[1] - heavy["y"]) < 0.6:
            return action(move=(0.0, 0.0), heading=heavy.get("heading", 0.0))
        return nav_action(heavy, bench, arena)

    if phase == "road":
        if rx > 6.7 and ry > 11.5:
            state["route"] = "around"
        return nav_action(heavy, wf(team, (7.24, 11.58)), arena)
    if phase == "around":
        if ry > 12.12 and rx < 4.9:
            state["route"] = "corridor"
        return drive(heavy, wf(team, (4.10, 12.18)))
    if phase == "corridor":
        if ry > 13.12:
            state["route"] = "turn"
        else:
            return drive(heavy, wf(team, (4.06, 13.35)), heading=(math.pi / 2 if team == "red" else -math.pi / 2))
    if phase == "turn":
        wanted = (0.0 if team == "red" else math.pi) + float(state.get("bump_offset", 0.0) or 0.0)
        if abs(angle_diff(heavy.get("heading", 0.0), wanted)) < 0.07 and abs(yaw_speed(heavy)) < 0.15:
            state["route"] = "bumps"
            state["wp"] = 0
            state["bump_best"] = rx
            state["bump_progress_t"] = t
            phase = "bumps"
        else:
            return action(move=(0.0, 0.0), heading=wanted)
    if phase == "back":
        if rx < 4.72 and ry < 13.45:
            state["route"] = "corridor"
        else:
            wanted = (0.0 if team == "red" else math.pi)
            return drive(heavy, wf(team, (4.5, 13.2)), heading=wanted, power=120)
    if phase == "bumps":
        if rx > 8.9:
            state["route"] = "deck"
            state["wp"] = 0
        else:
            wanted = (0.0 if team == "red" else math.pi) + float(state.get("bump_offset", 0.0) or 0.0)
            best = float(state.get("bump_best", rx) or rx)
            if rx > best + 0.08:
                state["bump_best"] = rx
                state["bump_progress_t"] = t
            last = float(state.get("bump_progress_t", t) or t)
            if t - last > 1.1 and rx > 5.15:
                attempts = int(state.get("bump_attempts", 0)) + 1
                offsets = [0.0, -0.12, 0.12, -0.2, 0.2, 0.0]
                state["bump_attempts"] = attempts
                state["bump_offset"] = offsets[min(attempts, len(offsets) - 1)]
                state["bump_best"] = 0.0
                state["bump_progress_t"] = t
                state["route"] = "back"
                return drive(heavy, wf(team, (4.5, 13.2)), heading=(0.0 if team == "red" else math.pi), power=120)
            return drive(heavy, wf(team, (9.3, 13.38)), heading=wanted, power=120)
    if phase == "deck":
        waypoints = [(11.72, 12.14), (11.72, 10.66), (12.0, 6.65), (13.2, 7.0)]
        index = int(state.get("wp", 0))
        if index >= len(waypoints):
            return drive(heavy, target)
        wp = waypoints[index]
        if math.hypot(wp[0] - rx, wp[1] - ry) < 0.38:
            index += 1
            state["wp"] = index
            if index >= len(waypoints):
                return drive(heavy, target)
            wp = waypoints[index]
        world = wf(team, wp)
        if index < 4:
            return nav_action(heavy, world, arena)
        return drive(heavy, world)
    return drive(heavy, target)


def heavy_return_to_workbench(heavy, state, arena, team, t):
    rx, ry = rf(team, heavy["x"], heavy["y"])
    phase = state.get("return", "deck")
    bench = workbench_point(heavy, arena)
    if phase == "deck":
        wps = [(12.0, 6.65), (12.0, 9.8), (12.0, 12.7), (11.9, 13.9), (10.6, 13.9), (9.3, 13.38)]
        idx = int(state.get("ret_wp", 0))
        if idx >= len(wps):
            state["return"] = "bumps"
            phase = "bumps"
        else:
            wp = wps[idx]
            if math.hypot(wp[0] - rx, wp[1] - ry) < 0.48:
                idx += 1
                state["ret_wp"] = idx
                if idx >= len(wps):
                    state["return"] = "bumps"
                    phase = "bumps"
                else:
                    wp = wps[idx]
            if phase == "deck":
                world = wf(team, wp)
                if idx < 5:
                    return nav_action(heavy, world, arena)
                return drive(heavy, world)
    if phase == "bumps":
        if rx < 4.9:
            state["return"] = "corridor_back"
            return drive(heavy, wf(team, (4.12, 12.2)))
        wanted = math.pi if team == "red" else 0.0
        return drive(heavy, wf(team, (4.1, 13.42)), heading=wanted, power=120)
    if phase == "corridor_back":
        if ry < 12.55 or math.hypot(4.12 - rx, 12.2 - ry) < 0.45:
            state["return"] = "field"
            state["ret_wp"] = 0
        else:
            return drive(heavy, wf(team, (4.12, 12.2)))
    if phase == "field":
        wps = [(6.0, 11.9), (7.24, 11.6), (7.3, 10.5), (5.2, 10.35), (3.2, 10.65), (2.7, 11.6), (1.9, 12.2), (1.35, 12.65)]
        idx = int(state.get("ret_wp", 0))
        if idx >= len(wps):
            if math.hypot(bench[0] - heavy["x"], bench[1] - heavy["y"]) < 0.24:
                return action(move=(0.0, 0.0), heading=heavy.get("heading", 0.0))
            return drive(heavy, bench)
        wp = wps[idx]
        if math.hypot(wp[0] - rx, wp[1] - ry) < 0.48:
            idx += 1
            state["ret_wp"] = idx
            if idx >= len(wps):
                return action(move=(0.0, 0.0), heading=heavy.get("heading", 0.0))
            wp = wps[idx]
        return drive(heavy, wf(team, wp))
    return action(move=(0.0, 0.0), heading=heavy.get("heading", 0.0))


def assembly_command(asm):
    op = str(asm.get("operation") or "").lower()
    kw = {"move": (0.0, 0.0)}
    core = asm.get("cores") or []
    target = asm.get("target_rotation", 0.0)
    if not target and core:
        target = core[0].get("target_rotation", 0.0)
    if "insert" in op:
        kw["assembly_insert"] = True
    elif "lift" in op:
        kw["assembly_lift"] = True
    elif "flip" in op:
        kw["assembly_flip"] = True
    elif "rotat" in op:
        kw["assembly_rotate"] = target
    elif "confirm" in op or "verif" in op:
        kw["assembly_confirm"] = True
    else:
        kw["assembly_insert"] = True
    return action(**kw)


def heavy_target(heavy, obs):
    """Best 42 mm target: exposed base, then stationary/weak outpost, then visible robots."""
    team = obs["team"]
    enemy = ENEMY[team]
    t = obs["time"]
    base = obs["bases"].get(enemy)
    pos = obs["positions"].get(enemy + "_outpost") or {}
    base_vulnerable = not (pos.get("controller") == enemy and pos.get("control") == "full")
    if base and base.get("hp", 0) > 0 and base_vulnerable and dist(heavy, base) <= 17.8:
        return dict(base, kind="base"), True, "base"
    outpost = obs["outposts"].get(enemy)
    if outpost and outpost.get("hp", 0) > 0 and outpost.get("owner", enemy) != team and dist(heavy, outpost) <= 18.0:
        if t >= 180.0 or outpost.get("hp", 0) < 350 or outpost.get("rotation_stopped"):
            return dict(outpost, kind="outpost"), True, "outpost"
    enemy_robot = nearest_visible(heavy, obs, 13.0)
    if enemy_robot is not None:
        return enemy_robot, False, "robot"
    return None, False, "none"


def decide_heavy(heavy, obs, state):
    team = obs["team"]
    arena = obs["arena"]
    asm = obs["assemblies"][team]
    t = obs["time"]
    if not heavy["alive"]:
        state["heavy_dead"] = True
        return action()
    if state.get("heavy_dead"):
        state["heavy_dead"] = False
        for key in ("route", "wp", "return", "ret_wp", "bump_attempts", "bump_offset", "bump_best", "bump_progress_t"):
            state.pop(key, None)
        rx0, _ = rf(team, heavy["x"], heavy["y"])
        if rx0 > 8.7 and 3 not in {int(x) for x in obs["teams"][team].get("completed_difficulties") or []}:
            state["route"] = "deck"
            state["wp"] = 4

    completed = {int(x) for x in obs["teams"][team].get("completed_difficulties") or []}
    op = str(asm.get("operation") or "idle").lower()
    active_assembly = op not in ("idle", "complete")
    total = total_units(heavy)
    pickup = heavy.get("unit_pickup") or {}

    # Opening: collect the three energy units needed for levels 1-3.
    if not completed and not active_assembly and total < 3:
        point = resource_pickup_point(heavy, arena)
        if math.hypot(point[0] - heavy["x"], point[1] - heavy["y"]) < 0.16:
            return action(move=(0.0, 0.0), pick_unit=True)
        return nav_action(heavy, point, arena)
    if pickup.get("stage") in ("approaching", "gripping", "lifting", "stowing"):
        return action(move=(0.0, 0.0), pick_unit=True)

    if active_assembly:
        return assembly_command(asm)

    launcher = heavy.get("launcher")
    bench = workbench_point(heavy, arena)

    # After level 3 the launcher is unlocked. Fetch it from the workbench; installing it
    # only after crossing the road bumps keeps the heavy light enough to climb them.
    if 3 in completed and launcher in ("locked", "unlocked", "installing"):
        near_bench = math.hypot(bench[0] - heavy["x"], bench[1] - heavy["y"]) < 0.47 and math.hypot(heavy.get("vx", 0.0), heavy.get("vy", 0.0)) < 0.12
        if near_bench:
            return action(move=(0.0, 0.0), install_launcher=True)
        return heavy_return_to_workbench(heavy, state, arena, team, t)

    park_red = (13.2, 7.0)
    park = wf(team, park_red)
    at_park = math.hypot(park[0] - heavy["x"], park[1] - heavy["y"]) < 0.36
    speed = math.hypot(heavy.get("vx", 0.0), heavy.get("vy", 0.0))
    next_level = 1 if 1 not in completed else (2 if 2 not in completed else (3 if 3 not in completed else 4))
    unlock_time = {1: 0.0, 2: 60.0, 3: 120.0, 4: 180.0}.get(next_level, 9999.0)

    if next_level <= 3:
        if at_park and speed < 0.12:
            if t + 0.05 >= unlock_time and float(asm.get("repeat_cooldown_s", 0.0) or 0.0) <= 0.0:
                if total_units(heavy) > 0:
                    return action(move=(0.0, 0.0), assembly=next_level, assembly_insert=True)
            return action(move=(0.0, 0.0), heading=heavy.get("heading", 0.0))
        rx, ry = rf(team, heavy["x"], heavy["y"])
        if t > 108.0 and rx < 8.8 and state.get("route") not in ("fallback", None):
            state["route"] = "fallback"
        return heavy_to_assembly(heavy, state, arena, park_red, team, t)

    # All three assembly levels are complete and the launcher is fitted: take up a firing
    # position on the open ground with line of sight over the central highland.
    spot = wf(team, (9.0, 10.8))
    if math.hypot(spot[0] - heavy["x"], spot[1] - heavy["y"]) > 0.55:
        return nav_action(heavy, spot, arena)

    target, is_structure, kind = heavy_target(heavy, obs)
    act = action(move=(0.0, 0.0), heading=heavy.get("heading", 0.0))
    if target is None:
        base = obs["bases"].get(ENEMY[team])
        if base is not None:
            look_yaw = math.atan2(base["y"] - heavy["y"], base["x"] - heavy["x"])
            act["aim"] = look_yaw
            act["pitch"] = 0.04
        return act
    if is_structure:
        tgt = dict(target, kind=kind)
        yaw, pitch = aim_data(heavy, tgt)
        yaw_tol, pitch_tol = 0.018, 0.025
    else:
        tgt = lead_target(heavy, target)
        yaw, pitch = aim_data(heavy, tgt)
        yaw_tol, pitch_tol = 0.020, 0.025
    act["aim"], act["pitch"] = yaw, compensated_pitch(heavy, pitch)
    unlocked = (3 in completed) or (t + 0.05 >= float(obs["teams"][team].get("launcher_unlock_s", 300.0)))
    launcher = heavy.get("launcher")
    if not unlocked or heavy.get("weak") or heavy.get("launcher_interlock") or heavy.get("launcher_fault") or heavy.get("overheated") or heavy.get("red_card"):
        return act
    if heavy.get("ammo", 0) <= 0:
        return act
    if not aligned(heavy, yaw, pitch, yaw_tol, pitch_tol):
        return act
    if launcher == "fitted":
        # The first 42 mm shot installs the launcher and deals no damage.
        act["fire"] = True
    elif launcher == "installed":
        max_heat = float(heavy.get("max_heat", 0) or 0)
        if float(heavy.get("heat", 0) or 0) + 100.0 <= max_heat + 1e-6:
            act["fire"] = True
    return act


# ---------------------------------------------------------------------------
# Aerial
# ---------------------------------------------------------------------------

def update_outpost_omega(obs, outpost, state):
    rot = outpost.get("rotation")
    if rot is None:
        return 0.0
    t = obs["time"]
    info = state.setdefault("outpost_rot", {})
    omega = float(info.get("omega", 1.8) or 1.8)
    last_t, last_a = info.get("t"), info.get("angle")
    if last_t is not None and last_a is not None and 0.04 <= t - last_t <= 0.35:
        w = angle_diff(rot, last_a) / (t - last_t)
        if 0.4 <= w <= 4.0:
            omega = w
    info.update(t=t, angle=rot, omega=omega)
    return omega


def predicted_plates(plates, outpost, omega, lead):
    cx, cy = outpost["x"], outpost["y"]
    a = omega * lead
    ca, sa = math.cos(a), math.sin(a)
    result = []
    for p in plates:
        c, n = p["center"], p["normal"]
        dx, dy = c[0] - cx, c[1] - cy
        pc = [cx + dx * ca - dy * sa, cy + dx * sa + dy * ca, c[2]]
        pn = [n[0] * ca - n[1] * sa, n[0] * sa + n[1] * ca, n[2]]
        q = dict(p)
        q["center"], q["normal"] = pc, pn
        result.append(q)
    return result


def decide_aerial(robot, obs, state):
    team = obs["team"]
    enemy = ENEMY[team]
    t = obs["time"]
    pos = obs["positions"].get(enemy + "_outpost") or {}
    base_vulnerable = not (pos.get("controller") == enemy and pos.get("control") == "full")
    outpost = obs["outposts"].get(enemy)
    base = obs["bases"].get(enemy)
    outpost_alive = bool(outpost and outpost.get("hp", 0) > 0 and outpost.get("owner", enemy) != team)
    base_alive = bool(base and base.get("hp", 0) > 0)
    omega = 0.0
    # The rotating outpost is hard for point-sized drones to hit; wait for the rotor to
    # lock at 180 s. Before that use them on an exposed stationary base armor instead.
    if t >= 180.0 and outpost_alive:
        plates = hostile_plates(obs, "outpost")
        target_kind = "outpost"
    elif base_alive and base_vulnerable:
        plates = hostile_plates(obs, "base")
        target_kind = "base"
    else:
        plates = []
        target_kind = "hold"

    stage = wf(team, (11.2, 9.8))
    hangar_x, hangar_y = robot["x"], robot["y"]
    commands = {}
    for d in get_drones(robot):
        key = str(d["index"])
        dstate = d.get("state")
        if dstate == "disabled":
            continue
        battery = float(d.get("battery_wh", 0.0) or 0.0)
        if dstate == "down":
            commands[key] = {"launch": True} if battery > 0.35 else {"land": True}
            continue
        if dstate == "docked":
            if t < 240.0 and (outpost_alive or (base_alive and base_vulnerable)):
                commands[key] = {"launch": True}
            else:
                commands[key] = {"dock": True}
            continue
        if battery < 0.25:
            commands[key] = {"dock": True} if dstate == "flying" else {"land": True}
            continue
        # Clear the hangar pad before descending; several docks are directly over the platform.
        if t < 1.8 or target_kind == "hold" or not plates:
            commands[key] = {"goto": [stage[0], stage[1], 2.20]}
            continue
        plate = plates[(d["index"] - 1) % len(plates)]
        c = plate["center"]
        dx, dy, dz = c[0] - d["x"], c[1] - d["y"], c[2] - d["z"]
        length = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
        commands[key] = {"move": [dx / length, dy / length, max(-1.0, min(1.0, dz / length))]}
    return action(drones=commands)


# ---------------------------------------------------------------------------
# Infantry and sentry
# ---------------------------------------------------------------------------

def go_supply(robot, obs):
    team = obs["team"]
    supply = wf(team, SUPPLY_RED)
    if math.hypot(supply[0] - robot["x"], supply[1] - robot["y"]) < 0.55:
        return action(move=(0.0, 0.0), heading=robot.get("heading", 0.0))
    return nav_action(robot, supply, obs["arena"])


def decide_infantry(robot, obs, state, slot):
    team = obs["team"]
    enemy = ENEMY[team]
    t = obs["time"]
    arena = obs["arena"]
    if not robot["alive"]:
        return action()
    if robot["weak"]:
        return go_supply(robot, obs)

    positions = obs["positions"]
    control_outpost = (positions.get(enemy + "_outpost") or {}).get("controller") == team
    slot3 = next((r for r in obs["robots"] if str(r.get("slot")) == "3"), None)
    slot3_alive = bool(slot3 and slot3.get("alive"))
    at_fortress = False
    if slot == "3" and t >= 180.0 and control_outpost:
        anchor_red = FORTRESS_RED
        zone_id = enemy + "_fortress"
        at_fortress = True
    elif slot == "4" and t >= 180.0 and control_outpost and not slot3_alive:
        anchor_red = FORTRESS_RED
        zone_id = enemy + "_fortress"
        at_fortress = True
    else:
        # Slot 4 takes the flank tip of the enemy central strip, mirrored for both sides;
        # it keeps the point blocked and has a clean line on the opposing road approach.
        anchor_red = (15.6, 11.3) if slot == "4" else ENEMY_CENTRAL_RED
        zone_id = enemy + "_central"
    anchor = wf(team, anchor_red)

    need_move = (not in_zone(obs, robot, zone_id)) or (math.hypot(anchor[0] - robot["x"], anchor[1] - robot["y"]) > 0.85)
    if need_move:
        act = nav_action(robot, anchor, arena)
    else:
        act = action(move=(0.0, 0.0), heading=robot.get("heading", 0.0))

    # Choose target: nearby enemy robot first; otherwise a useful structure.
    max_robot_range = 12.5 if slot == "3" and at_fortress else 10.5
    target = nearest_visible(robot, obs, max_robot_range)
    if target is not None:
        return apply_target_action(robot, act, target, obs, is_structure=False)

    base = obs["bases"].get(enemy)
    pos = positions.get(enemy + "_outpost") or {}
    base_vulnerable = not (pos.get("controller") == enemy and pos.get("control") == "full")
    if at_fortress and base and base.get("hp", 0) > 0 and base_vulnerable and dist(robot, base) <= 11.0:
        return apply_target_action(robot, act, base, obs, is_structure=True, kind="base")
    outpost = obs["outposts"].get(enemy)
    if outpost and outpost.get("hp", 0) > 0 and outpost.get("owner", enemy) != team and dist(robot, outpost) <= 11.0:
        if t >= 180.0 or outpost.get("rotation_stopped") or outpost.get("hp", 0) < 300:
            return apply_target_action(robot, act, outpost, obs, is_structure=True, kind="outpost")
    # No visible target: turn the camera toward the likely enemy side so it can acquire one.
    look = wf(team, (21.43, 7.5)) if at_fortress else wf(team, ENEMY_CENTRAL_RED)
    act["aim"] = math.atan2(look[1] - robot["y"], look[0] - robot["x"])
    act["pitch"] = 0.04
    return act


def decide_sentry(robot, obs, state):
    team = obs["team"]
    t = obs["time"]
    arena = obs["arena"]
    if not robot["alive"]:
        return action()
    if robot["weak"]:
        return go_supply(robot, obs)

    anchor = wf(team, CENTRAL_RED)
    if not in_zone(obs, robot, team + "_central"):
        # While moving to the post use the default move posture (fast, but exposed).
        desired = "move"
        act = nav_action(robot, anchor, arena)
        ready_at = float(robot.get("posture_ready_at") or 0.0)
        if robot.get("posture") != desired and t + 0.05 >= ready_at:
            act["posture"] = desired
            return act
        return act

    target = nearest_visible(robot, obs, 13.0)
    want_attack = target is not None and robot.get("hp", 0) > 0.65 * max(1.0, robot.get("max_hp", 400.0))
    desired = "attack" if want_attack else "defense"
    act = action(move=(0.0, 0.0), heading=robot.get("heading", 0.0))
    ready_at = float(robot.get("posture_ready_at") or 0.0)
    if robot.get("posture") != desired and t + 0.05 >= ready_at:
        act["posture"] = desired
        return act

    # Spend the 15 s enhanced budgets carefully: attack burst when an enemy is close,
    # defensive emergency when badly hurt.
    cds = state.setdefault("enh_cd", {})
    if target is not None and not robot.get("posture_enhanced"):
        d = dist(robot, target)
        if desired == "attack" and d <= 7.0 and t >= float(cds.get("attack", 0.0)):
            act["posture_enhanced"] = True
            cds["attack"] = t + 35.0
        elif desired == "defense" and robot.get("hp", 0) <= 0.45 * max(1.0, robot.get("max_hp", 400.0)) and d <= 10.0 and t >= float(cds.get("defense", 0.0)):
            act["posture_enhanced"] = True
            cds["defense"] = t + 40.0

    if target is not None:
        act = apply_target_action(robot, act, target, obs, is_structure=False)
    else:
        look = wf(team, ENEMY_CENTRAL_RED)
        act["aim"] = math.atan2(look[1] - robot["y"], look[0] - robot["x"])
        act["pitch"] = 0.04
    return act


# ---------------------------------------------------------------------------
# Shared economy
# ---------------------------------------------------------------------------

def pending_count(robot):
    pending = robot.get("pending_ammo")
    if not pending:
        return 0
    if isinstance(pending, (int, float)):
        return int(pending)
    if isinstance(pending, dict):
        try:
            return int(pending.get("amount", pending.get("count", 0)) or 0)
        except Exception:
            return 0
    if isinstance(pending, list):
        total = 0
        for item in pending:
            if isinstance(item, dict):
                total += int(item.get("amount", item.get("count", 0)) or 0)
        return total
    return 0


def economy(obs, actions, state, state_budget):
    team = obs["team"]
    t = obs["time"]
    robots = {str(r.get("slot")): r for r in obs["robots"]}
    resources = float(state_budget[0])
    cds = state.setdefault("buy_cd", {})
    if t < 1.05:
        return
    enemy = ENEMY[team]

    def spend(cost):
        nonlocal resources
        if resources - cost < 0:
            return False
        resources -= cost
        return True

    def add(slot, key, value):
        if slot in actions and isinstance(actions[slot], dict):
            actions[slot][key] = value

    # Revive key robots before buying more ammunition.
    for slot in ("7", "1", "4", "3"):
        r = robots.get(slot)
        if not r or r.get("alive") or r.get("role") == "aerial":
            continue
        cost = float(instant_revive_cost(r, t))
        if t < 12.0 or t > 400.0:
            continue
        reserve = 40.0
        if resources - cost >= reserve and spend(cost):
            add(slot, "revive", True)

    # Ammunition: initial loadout at ~1.2 s, then replenish when disengaged.
    def disengaged(r):
        return (t - float(r.get("last_shot_time", -1000.0) or -1000.0) >= 6.0
                and t - float(r.get("last_damage_time", -1000.0) or -1000.0) >= 6.0
                and not (actions.get(str(r.get("slot")), {}) or {}).get("fire", False))

    for slot in ("3", "4", "1", "7"):
        r = robots.get(slot)
        if not r or not r.get("alive") or r.get("weak") or r.get("role") == "aerial":
            continue
        if t < float(cds.get(slot, 0.0)):
            continue
        if not disengaged(r):
            continue
        ammo = int(r.get("ammo", 0) or 0) + pending_count(r)
        if slot in ("3", "4"):
            if ammo < 55 and float(obs["teams"][team].get("purchased_17", 0)) < 990:
                cost = 150.0
                if resources - cost >= RESERVE and spend(cost):
                    add(slot, "buy_ammo", {"amount": 100, "remote": True})
                    cds[slot] = t + 7.0
        elif slot == "1":
            want42 = 20 if t > 60.0 else 10
            if ammo < want42 and float(obs["teams"][team].get("purchased_42", 0)) < 95:
                cost = 150.0
                if resources - cost >= RESERVE and spend(cost):
                    add(slot, "buy_ammo", {"amount": 10, "remote": True})
                    cds[slot] = t + 7.0
        elif slot == "7":
            if ammo < 75 and float(obs["teams"][team].get("purchased_17", 0)) < 990:
                cost = 150.0
                if resources - cost >= RESERVE + 80.0 and spend(cost):
                    add(slot, "buy_ammo", {"amount": 100, "remote": True})
                    cds[slot] = t + 7.0

    # Out-of-combat remote heal for hurt ground robots.
    for slot in ("7", "4", "3", "1"):
        r = robots.get(slot)
        if not r or not r.get("alive") or r.get("weak") or r.get("role") == "aerial":
            continue
        hp = float(r.get("hp", 0) or 0)
        max_hp = float(r.get("max_hp", 1) or 1)
        if hp >= 0.45 * max_hp:
            continue
        if r.get("pending_heal"):
            continue
        if not disengaged(r):
            continue
        cost = float(remote_heal_cost(t))
        if resources - cost >= RESERVE + 40.0 and spend(cost):
            add(slot, "remote_heal", True)


# ---------------------------------------------------------------------------
# Stuck recovery for infantry and sentry
# ---------------------------------------------------------------------------

def nav_escape(robot, act, state, key, t):
    """Bounded lateral sidestep when a robot keeps moving but makes no progress."""
    move = act.get("move")
    track = state.setdefault("nav_stuck", {})
    if not move or math.hypot(move[0], move[1]) < 0.2 or robot.get("tipped") or robot.get("weak"):
        track.pop(key, None)
        return act
    rec = track.get(key)
    if rec is None:
        rec = {"t": t, "x": robot["x"], "y": robot["y"], "until": 0.0, "n": 0, "ex": 0.0, "ey": 0.0}
        track[key] = rec
    if t < rec.get("until", 0.0):
        out = dict(act)
        out["move"] = [rec["ex"], rec["ey"]]
        return out
    if math.hypot(robot["x"] - rec["x"], robot["y"] - rec["y"]) >= 0.35:
        rec.update(t=t, x=robot["x"], y=robot["y"])
        return act
    if t - rec["t"] >= 2.0:
        length = math.hypot(move[0], move[1]) or 1.0
        sign = 1.0 if rec["n"] % 2 == 0 else -1.0
        rec["ex"] = sign * (-move[1] / length)
        rec["ey"] = sign * (move[0] / length)
        rec["n"] += 1
        rec["until"] = t + 1.1
        rec["t"] = t
        rec["x"], rec["y"] = robot["x"], robot["y"]
        out = dict(act)
        out["move"] = [rec["ex"], rec["ey"]]
        return out
    return act


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def act(observation, state):
    obs = observation
    if not isinstance(state, dict):
        state = {}
    state = dict(state)
    actions = {slot: action() for slot in obs["controlled_ids"]}
    if obs.get("tick", -1) == 0:
        if "3" in actions:
            actions["3"] = action(profile={"chassis": "power", "weapon": "cooling"})
        if "4" in actions:
            actions["4"] = action(profile={"chassis": "hp", "weapon": "cooling"})

    try:
        resources = float(obs["teams"][obs["team"]].get("resources", 0.0) or 0.0)
        budget = [resources]
        for robot in obs["robots"]:
            slot = str(robot.get("slot"))
            if slot not in actions:
                continue
            try:
                if robot.get("role") == "aerial":
                    actions[slot] = decide_aerial(robot, obs, state)
                elif robot.get("role") == "heavy":
                    if slot == "1":
                        actions[slot] = decide_heavy(robot, obs, state)
                elif robot.get("role") == "sentry":
                    actions[slot] = nav_escape(robot, decide_sentry(robot, obs, state), state, slot, obs["time"])
                elif robot.get("role") == "infantry":
                    actions[slot] = nav_escape(robot, decide_infantry(robot, obs, state, slot), state, slot, obs["time"])
                else:
                    actions[slot] = action()
            except Exception:
                actions[slot] = action(move=(0.0, 0.0))
        # The heavy at the workbench / assembly is handled even on the first tick.
        if obs.get("tick", -1) == 0:
            if "3" in actions:
                actions["3"]["profile"] = {"chassis": "power", "weapon": "cooling"}
            if "4" in actions:
                actions["4"]["profile"] = {"chassis": "hp", "weapon": "cooling"}
        try:
            economy(obs, actions, state, budget)
        except Exception:
            pass
    except Exception:
        pass
    return actions, state
