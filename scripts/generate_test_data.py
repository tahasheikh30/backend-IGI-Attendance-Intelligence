"""
Generates realistic test attendance exports (.xlsx) for three IGI companies, in the exact
column layout the importer expects (see app/services/ingest.py).

    python scripts/generate_test_data.py                # writes ./test-data/*.xlsx
    python scripts/generate_test_data.py --out D:\\seed --end 2026-11-28

Companies and headcount:
    IGI General Insurance   120 employees   emp no 10001..10120
    IGI Life Insurance       95 employees   emp no 20001..20095
    IGI Securities           54 employees   emp no 30001..30054

Date range: from the start of the pay period three periods back (pay periods run 19th to 18th)
up to --end (default: yesterday). One file per company per pay period, so the Uploads history
looks like a real monthly routine. Output is deterministic (fixed random seed): re-running gives
the same people and the same days, and re-uploading simply overwrites the same (employee, date) rows.

Each employee gets a punctuality profile (mostly punctual, some habitually late, a few who leave
early), so dashboards, rankings and trends have something to show. Weekends are rest days, public
holidays are marked, and there is a sprinkling of leave, missing punches and overtime. A small
evening shift in Customer Services exercises the non-standard shift rules.

Only needs openpyxl (already in requirements.txt). Writes no database rows itself: upload the files
through the app (the Uploads page, or POST /api/upload).
"""

import argparse
import datetime
import random
from pathlib import Path

from openpyxl import Workbook

HEADERS = [
    "Employee No", "Employee Name", "Employee Status", "Company Name", "Business Unit", "Grade", "Date", "Day",
    "Shift(DWS)", "Shift Start Time", "Clock In ID", "Shift End Time", "Date In", "Time In", "Clock Out ID",
    "Date Out", "Time Out", "Late Coming", "Early Going", "Remarks", "Holiday",
]

# (company name, file slug, first emp no, headcount, {department: weight})
COMPANIES = [
    ("IGI General Insurance", "igi-general", 10001, 120, {
        "Underwriting": 16, "Claims": 18, "Finance": 12, "Information Technology": 12, "HR & Admin": 8,
        "Sales & Distribution": 20, "Reinsurance": 6, "Customer Services": 18, "Compliance & Risk": 6,
        "Internal Audit": 4,
    }),
    ("IGI Life Insurance", "igi-life", 20001, 95, {
        "Actuarial": 6, "Bancassurance": 16, "Agency Sales": 18, "Policy Servicing": 14, "Claims": 10,
        "Finance": 9, "Information Technology": 9, "HR & Admin": 7, "Compliance & Risk": 6,
    }),
    ("IGI Securities", "igi-securities", 30001, 54, {
        "Equity Sales": 14, "Research": 7, "Operations": 11, "Compliance & Risk": 5, "Finance": 6,
        "Information Technology": 6, "Corporate Finance": 5,
    }),
]

# Pakistan public holidays that fall in the generated range (weekday ones only matter).
# 12 Rabi-ul-Awwal is moon-dependent; 26 Aug 2026 is the expected date.
PUBLIC_HOLIDAYS = {
    datetime.date(2026, 8, 26): "Public Holiday (Eid Milad-un-Nabi)",
    datetime.date(2026, 11, 9): "Public Holiday (Iqbal Day)",
    datetime.date(2026, 12, 25): "Public Holiday (Quaid-e-Azam Day)",
}

MALE = ["Ahmed", "Ali", "Hassan", "Usman", "Bilal", "Hamza", "Omar", "Faisal", "Imran", "Kamran", "Zeeshan", "Saad",
        "Danish", "Asad", "Fahad", "Junaid", "Adnan", "Salman", "Waqas", "Shahzaib", "Taimoor", "Arsalan", "Haris",
        "Rizwan", "Noman", "Talha", "Mustafa", "Owais", "Shoaib", "Yasir", "Moiz", "Hamid", "Babar", "Raza", "Sohail"]
FEMALE = ["Ayesha", "Fatima", "Sana", "Hira", "Maryam", "Zainab", "Amna", "Mahnoor", "Sadia", "Rabia", "Nida", "Iqra",
          "Saba", "Areeba", "Komal", "Mehwish", "Anum", "Khadija", "Hafsa", "Sidra", "Alishba", "Bushra", "Laiba"]
SURNAMES = ["Khan", "Ahmed", "Sheikh", "Siddiqui", "Qureshi", "Malik", "Hussain", "Raza", "Chaudhry", "Butt",
            "Mirza", "Abbasi", "Baig", "Javed", "Iqbal", "Hashmi", "Rizvi", "Ansari", "Farooqui", "Memon", "Shah",
            "Zaidi", "Jafri", "Naqvi", "Awan", "Rana", "Bhatti", "Lodhi", "Saleem", "Aslam", "Akhtar", "Usmani"]

GRADES = ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8"]
GRADE_WEIGHTS = [10, 18, 22, 20, 14, 9, 5, 2]

# (profile, weight, mean clock-in minutes after 09:00, spread, chance of leaving before 17:30, chance of overtime)
PROFILES = [
    ("early_bird", 18, -12, 5, 0.02, 0.10),
    ("punctual", 47, 2, 6, 0.04, 0.12),
    ("borderline", 18, 12, 9, 0.06, 0.08),
    ("habitually_late", 10, 28, 15, 0.08, 0.05),
    ("leaves_early", 7, 3, 7, 0.40, 0.02),
]


def t(minutes: float) -> datetime.time:
    m = int(round(minutes)) % (24 * 60)
    return datetime.time(m // 60, m % 60, random.randint(0, 59))


def pay_period_start(day: datetime.date) -> datetime.date:
    if day.day >= 19:
        return day.replace(day=19)
    prev = day.replace(day=1) - datetime.timedelta(days=1)
    return prev.replace(day=19)


def back_periods(start: datetime.date, n: int) -> datetime.date:
    for _ in range(n):
        start = pay_period_start(start - datetime.timedelta(days=1))
    return start


def build_people(company, slug, first_no, headcount, depts):
    used = set()
    names, weights = list(depts), list(depts.values())
    people = []
    for i in range(headcount):
        while True:
            female = random.random() < 0.32
            name = f"{random.choice(FEMALE if female else MALE)} {random.choice(SURNAMES)}"
            if name not in used:
                used.add(name)
                break
        dept = random.choices(names, weights)[0]
        profile = random.choices(PROFILES, [p[1] for p in PROFILES])[0]
        evening = dept == "Customer Services" and random.random() < 0.3
        people.append({
            "emp_no": str(first_no + i),
            "name": name,
            "status": "Probation" if random.random() < 0.06 else "Active",
            "company": company,
            "dept": dept,
            "grade": random.choices(GRADES, GRADE_WEIGHTS)[0],
            "profile": profile,
            # Evening shift 14:00-22:00 sits outside the standard-shift ranges, so it is judged on its own times.
            "shift": ("EVE", 14 * 60, 22 * 60) if evening else ("DAY", 9 * 60, 17 * 60 + 30),
            "leave_rate": random.uniform(0.01, 0.06),
            "missing_rate": random.uniform(0.0, 0.025),
        })
    # A couple of extended leaves (a week or so) per company so leave reports have shape.
    for person in random.sample(people, k=max(2, headcount // 30)):
        person["long_leave_start"] = random.randint(5, 70)
    return people


def day_row(person, day: datetime.date, day_index: int):
    shift_code, start, end = person["shift"]
    base = {
        "Employee No": person["emp_no"], "Employee Name": person["name"], "Employee Status": person["status"],
        "Company Name": person["company"], "Business Unit": person["dept"], "Grade": person["grade"],
        "Date": datetime.datetime.combine(day, datetime.time()), "Day": day.strftime("%A"),
        "Shift(DWS)": shift_code, "Shift Start Time": t(start).replace(second=0),
        "Shift End Time": t(end).replace(second=0), "Clock In ID": None, "Clock Out ID": None,
        "Date In": None, "Time In": None, "Date Out": None, "Time Out": None,
        "Late Coming": None, "Early Going": None, "Remarks": None, "Holiday": None,
    }

    if day.weekday() >= 5:  # Saturday, Sunday
        base.update({"Shift(DWS)": "OFF", "Shift Start Time": None, "Shift End Time": None, "Remarks": "Rest Day"})
        return base
    if day in PUBLIC_HOLIDAYS:
        base.update({"Remarks": PUBLIC_HOLIDAYS[day], "Holiday": "Yes"})
        return base

    long_start = person.get("long_leave_start")
    if (long_start is not None and long_start <= day_index < long_start + 7) or random.random() < person["leave_rate"]:
        base["Remarks"] = random.choice(["Annual Leave", "Casual Leave", "Sick Leave"])
        return base

    _, _, mean, spread, early_p, ot_p = person["profile"]
    if shift_code != "DAY":
        mean -= 15  # non-standard shifts get no 09:15-style grace, so evening staff aim to arrive before the start
    clock_in = start + random.gauss(mean, spread)
    if clock_in > start + 15:  # the source system's own flag, ignored by the app's policy but realistic
        base["Late Coming"] = f"{int(clock_in - start)} min"

    if random.random() < early_p:
        clock_out = end - random.uniform(10, 90)
        base["Early Going"] = f"{int(end - clock_out)} min"
    elif random.random() < ot_p:
        clock_out = end + random.uniform(35, 150)
    else:
        clock_out = end + random.uniform(-3, 25)

    in_t, out_t = t(clock_in), t(clock_out)
    base.update({
        "Clock In ID": f"IN-{person['emp_no']}", "Date In": base["Date"], "Time In": in_t,
        "Clock Out ID": f"OUT-{person['emp_no']}", "Date Out": base["Date"], "Time Out": out_t,
    })

    if random.random() < person["missing_rate"]:
        if random.random() < 0.5:
            base.update({"Time Out": None, "Date Out": None, "Clock Out ID": None, "Remarks": "Missing Out Punch"})
        else:
            base.update({"Time In": None, "Date In": None, "Clock In ID": None, "Remarks": "Missing In Punch"})
    return base


def write_file(path: Path, rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance"
    ws.append(HEADERS)
    for r in rows:
        ws.append([r[h] for h in HEADERS])
    for col, fmt in (("G", "yyyy-mm-dd"), ("M", "yyyy-mm-dd"), ("P", "yyyy-mm-dd"),
                     ("J", "hh:mm"), ("L", "hh:mm"), ("N", "hh:mm:ss"), ("Q", "hh:mm:ss")):
        for cell in ws[col][1:]:
            cell.number_format = fmt
    wb.save(path)


def main():
    yesterday = datetime.date.today() - datetime.timedelta(days=1)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="test-data", help="Folder to write the .xlsx files into")
    ap.add_argument("--end", default=yesterday.isoformat(), help="Last date to generate (YYYY-MM-DD)")
    ap.add_argument("--periods", type=int, default=3, help="Full pay periods to go back (default 3)")
    ap.add_argument("--seed", type=int, default=2026)
    args = ap.parse_args()

    random.seed(args.seed)
    end = datetime.date.fromisoformat(args.end)
    start = back_periods(pay_period_start(end), args.periods)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    days = [start + datetime.timedelta(days=i) for i in range((end - start).days + 1)]
    print(f"Generating {start} .. {end} ({len(days)} days) into {out.resolve()}")

    for company, slug, first_no, headcount, depts in COMPANIES:
        people = build_people(company, slug, first_no, headcount, depts)
        by_period: dict[datetime.date, list] = {}
        for index, day in enumerate(days):
            for person in people:
                by_period.setdefault(pay_period_start(day), []).append(day_row(person, day, index))
        for period_start, rows in sorted(by_period.items()):
            period_end = min(end, max(r["Date"].date() for r in rows))
            path = out / f"{slug}_{period_start:%Y-%m-%d}_to_{period_end:%Y-%m-%d}.xlsx"
            write_file(path, rows)
            print(f"  {path.name}: {headcount} employees, {len(rows)} rows")


if __name__ == "__main__":
    main()
