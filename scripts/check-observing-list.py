#!/usr/bin/python3
"""Verify synthetic nights against a finer sky grid and a simple device state machine.

No network, camera, telescope driver, saved profile or wall clock is needed.
Run from the source tree using python3 scripts/check-observing-list.py.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
from math import ceil
from pathlib import Path
import random
import sys
from threading import Event

from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, FK5, SkyCoord, get_sun
from astropy.time import Time
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from astroweave.earth_orientation import offline_iers
from astroweave.observing import compile_steps
from astroweave.planning import build_plan
from astroweave.sequence import parse_json_plan


def replay(plan, rig, park, guided):
    steps = parse_json_plan(json.dumps(plan.steps))
    actions = compile_steps(steps, rig)
    parked, guiding = park, False
    elapsed, frames, focuses, pointings = 0., 0, [], 0
    for i, action in actions:
        kind = action["kind"]
        if kind == "window":
            assert not guiding
        elif kind == "unpark":
            assert parked and not guiding
            parked = False
        elif kind == "park":
            assert not guiding and not parked
            parked = True
        elif kind == "goto":
            assert not parked and not guiding
            pointings += 1
        elif kind == "stop_capture":
            guiding = False
        elif kind == "guide":
            assert not parked and not guiding and pointings
            guiding = True
        elif kind == "refocus":
            assert pointings and not parked and not guiding and elapsed >= 3600
            focuses.append(frames)
            elapsed = 0.
        elif kind == "expose":
            assert pointings and not parked and guiding == guided
            assert action["target"] == steps[i-1]["target"] and action["frame"] == "LIGHT"
            for _ in range(action["count"]):
                assert elapsed < 3600
                elapsed += action["exposure"]
                frames += 1
        else:
            raise AssertionError(kind)
    assert pointings == len(plan.scheduled)
    assert frames == plan.count * pointings and parked == park and not guiding
    return {"actions": len(actions), "frames": frames, "refocus_after": focuses}


def verify_sky(plan, start):
    dates, ra, dec = [], [], []
    cursor = start
    for item in plan.scheduled:
        assert cursor <= item.begin < item.end <= item.closes - 60
        cursor = item.end
        _, x, y = item.track.target
        length = int(ceil((item.end - item.begin) / 15)) + 1
        dates.extend(np.linspace(item.begin, item.end, length))
        ra.extend([x] * length)
        dec.extend([y] * length)
    if not dates:
        return dict(samples=0)
    site = plan.site
    loc = EarthLocation.from_geodetic(site["longitude"]*u.deg, site["latitude"]*u.deg, site["elevation"]*u.m)
    t = Time(dates, format="unix", location=loc)
    horizontal = AltAz(obstime=t, location=loc, pressure=0*u.hPa)
    objects = SkyCoord(ra, dec, unit="deg", frame="icrs")
    with offline_iers():
        low = float(np.min(objects.transform_to(horizontal).alt.deg))
        high_sun = float(np.max(get_sun(t).transform_to(horizontal).alt.deg))
        # Use each point's epoch, without reusing the planner's samples or mask.
        hour = t.sidereal_time("mean").deg - objects.transform_to(FK5(equinox=t)).ra.deg
        closest = float(np.min(abs((hour + 180) % 360 - 180)))
    assert low >= plan.altitude, (low, plan.altitude)
    assert high_sun <= plan.sun_limit, (high_sun, plan.sun_limit)
    assert closest >= 2.5, closest
    return dict(samples=len(dates), altitude_margin=low - plan.altitude,
                twilight_margin=plan.sun_limit - high_sun, transit_margin=closest - 2.5)


def night(i, generator):
    latitude = (-87., -64., -33., -15., 0., 23., 40., 62., 87.)[i % 9]
    longitude = (-180., 180., -74., 116.4, 0., 165., -5.)[i % 7]
    site = dict(latitude=latitude, longitude=longitude, elevation=generator.randrange(-60, 2600))
    midnight = datetime(2022, 1, 1, tzinfo=timezone.utc) + timedelta(days=(i*37) % 365)
    start = int((midnight + timedelta(hours=(18 - longitude/15 + generator.uniform(-4, 6)) % 24)).timestamp())
    n = (6, 9, 13, 14, 20, 32)[(i//2) % 6]
    targets = [(f"S{k}", generator.uniform(0, 360), generator.uniform(-80, 80)) for k in range(n)]
    exposure = generator.choice((2., 60., 180., 600., 900., 1850., 5400.))
    count = generator.choice((1, 2, 4, 5, 8, 10))
    guided, park = bool(i % 2), bool(i % 4 < 2)
    hours = generator.choice((0, 0, 6, 12, 24))
    altitude = generator.choice((10., 20., 30., 35.5, 40., 55., 70.))
    sun = generator.choice((-18, -12, -6))
    rig = dict(site, guide_timeout=40, guide_settle={"time": 8}, settle=5, goto_center=bool(i % 5),
               center_exposure=3., center_retries=i % 4, focus_settle=1., autofocus_exposure=2., filter_settle=1.)
    plan = build_plan(targets, site, altitude, dict(exposure=exposure, filter_slot=i % 5),
                      count, guided, guided, park, rig, start, Event(), hours=hours, sun_limit=sun)
    assert {entry.track.target for entry in plan.entries} == set(targets)
    assert len(plan.entries) == n and all(entry.note for entry in plan.entries)
    return dict(index=i, site=site, start=start, hours=hours, altitude=altitude, sun_limit=sun, targets=n,
                count=count, exposure=exposure, guided=guided, park=park, chosen=len(plan.scheduled),
                **verify_sky(plan, start), **replay(plan, rig, park, guided))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nights", type=int, default=36)
    parser.add_argument("--seed", type=int, default=7342)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not __debug__ or args.nights < 1:
        parser.error("Run without -O and specify at least one night")
    generator = random.Random(args.seed)
    results = [night(i, generator) for i in range(args.nights)]
    totals = {key: sum(row[key] for row in results)
              for key in ("targets", "chosen", "actions", "frames", "samples")}
    totals.update(nights=len(results), seed=args.seed, refocus=sum(len(row["refocus_after"]) for row in results))
    print(json.dumps(dict(summary=totals, nights=results) if args.json else totals, ensure_ascii=False))


if __name__ == "__main__":
    main()
