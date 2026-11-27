"""Write a synthetic ~10 km run as a FIT file, for testing the UI without real data."""
import math
import random
import sys
import datetime as dt

from fit_tool.fit_file_builder import FitFileBuilder
from fit_tool.profile.messages.activity_message import ActivityMessage
from fit_tool.profile.messages.file_id_message import FileIdMessage
from fit_tool.profile.messages.lap_message import LapMessage
from fit_tool.profile.messages.record_message import RecordMessage
from fit_tool.profile.messages.session_message import SessionMessage
from fit_tool.profile.profile_type import FileType, Manufacturer, Sport, SubSport

random.seed(7)
out = sys.argv[1] if len(sys.argv) > 1 else "sample-run.fit"
start = dt.datetime(2026, 11, 14, 13, 34, tzinfo=dt.timezone.utc)
t0 = int(start.timestamp() * 1000)

b = FitFileBuilder(auto_define=True, min_string_size=50)
fid = FileIdMessage()
fid.type = FileType.ACTIVITY
fid.manufacturer = Manufacturer.GARMIN.value
fid.product = 4260
fid.serial_number = 1
fid.time_created = t0
b.add(fid)

# ellipse loop (generic park), 2.4 km around, ~4 laps
clat, clon = 52.3580, 4.8686
rlat, rlon = 0.0032, 0.0072
dist = 0.0
alt = 20.0
hr = 95.0
records, laps = [], []
lap_start_i, lap_start_d = 0, 0.0
total_s = 3780
for s in range(total_s):
    walking = 1700 <= s < 1780
    pace = 6.4 * 60 + 25 * math.sin(s / 400) + random.uniform(-8, 8)  # s/km
    speed = (1.6 if walking else 1000 / pace)
    dist += speed
    ang = dist / 2400 * 2 * math.pi
    lat = clat + rlat * math.sin(ang)
    lon = clon + rlon * math.cos(ang)
    alt = 30 + 15 * math.sin(dist / 900) + 5 * math.sin(dist / 230)
    target = 100 if walking else 128 + min(s / 300, 12)
    hr += (target - hr) * 0.02 + random.uniform(-1, 1)
    cad = (110 if walking else 160) + random.uniform(-3, 3)
    r = RecordMessage()
    r.timestamp = t0 + s * 1000
    r.position_lat = lat
    r.position_long = lon
    r.distance = dist
    r.enhanced_speed = speed
    r.enhanced_altitude = alt
    r.heart_rate = int(hr)
    r.cadence = int(cad // 2)
    r.fractional_cadence = (cad / 2) % 1
    r.power = int((150 if walking else 320) + random.uniform(-30, 30))
    r.vertical_oscillation = (60 if walking else 87) + random.uniform(-4, 4)
    r.stance_time = 288 + random.uniform(-12, 12)
    r.vertical_ratio = 9.0 + random.uniform(-0.6, 0.6)
    r.step_length = 970 + random.uniform(-40, 40)
    records.append(r)
    if dist - lap_start_d >= 1000 or s == total_s - 1:
        lp = LapMessage()
        lp.timestamp = r.timestamp
        lp.start_time = t0 + lap_start_i * 1000
        lp.total_elapsed_time = s - lap_start_i + 1
        lp.total_timer_time = s - lap_start_i + 1
        lp.total_distance = dist - lap_start_d
        lp.avg_speed = (dist - lap_start_d) / (s - lap_start_i + 1)
        lp.avg_heart_rate = int(hr)
        laps.append(lp)
        lap_start_i, lap_start_d = s + 1, dist

b.add_all(records)
b.add_all(laps)
ses = SessionMessage()
ses.timestamp = t0 + total_s * 1000
ses.start_time = t0
ses.sport = Sport.RUNNING
ses.sub_sport = SubSport.GENERIC
ses.total_elapsed_time = total_s
ses.total_timer_time = total_s
ses.total_distance = dist
ses.avg_speed = dist / total_s
ses.max_speed = 3.3
ses.avg_heart_rate = 132
ses.max_heart_rate = 144
ses.total_calories = 739
ses.total_ascent = 70
ses.total_descent = 66
ses.total_training_effect = 2.9
ses.avg_running_cadence = 80
ses.num_laps = len(laps)
b.add(ses)
act = ActivityMessage()
act.timestamp = t0 + total_s * 1000
act.num_sessions = 1
b.add(act)
b.build().to_file(out)
print("wrote", out, round(dist), "m")
