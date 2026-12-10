"""Send each team that signed up for a final demo on a given day an email
confirming the time, instructor, and room of their demo. Each email carries
a calendar invite (.ics) for the demo, with the team's students and the
demo instructor as attendees and Dr. Kellogg as organizer.

Usage:
    python3 send_emails.py 12-10.csv [teams.csv] [--test ADDRESS]

If app-password.txt is absent, this is a dry run: the emails are printed
but not sent. If it is present, the emails are printed and then you are
asked to confirm before anything is sent.

--test ADDRESS sends only the first team's email, only to ADDRESS, with no
CCs and with ADDRESS as the invite's only attendee, so no student or other
instructor receives anything. Use it to check how the invite looks.
"""

import argparse
import csv
import datetime
import html
import os
import re
import smtplib
import sys
import time
from collections import defaultdict
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

SENDER = 'mjk76@njit.edu'
ORGANIZER_NAME = 'Martin Kellogg'
CC = ['mjk76@njit.edu', 'md685@njit.edu', 'jq55@njit.edu']
PASSWORD_FILE = 'app-password.txt'
DEMO_MINUTES = 10

# Keyed by the "Whose" column of the sign-up sheet:
# (name in emails, room, full name for invites, email).
INSTRUCTORS = {
    'Martin': ('Dr. Kellogg', 'GITC 4314', 'Martin Kellogg', 'mjk76@njit.edu'),
    'Mohit': ('Prof. Dale', 'GITC 4406', 'Mohit Dale', 'md685@njit.edu'),
    'Jeri': ('Prof. Qerimaj', 'GITC 4301', 'Jertishta Qerimaj', 'jq55@njit.edu'),
}

TEXT_TEMPLATE = """\
Team {team},

You're receiving this email because your team signed up to give your
final demo on {date}. Your demo is with the instructor below,
in their office:

{rows}

Be sure you arrive at least five minutes before your scheduled time;
if you are late, you will miss your slot and receive a zero.

Dr Kellogg
"""

HTML_TEMPLATE = """\
<div dir="ltr">
<div>Team {team},</div><div><br></div>
<div>You&#39;re receiving this email because your team signed up to give
your final demo on {date}. Your demo is with the instructor below, in
their office:</div><div><br></div>
<div><table cellspacing="0" cellpadding="0" border="1" style="font-size:10pt;font-family:Arial;border-collapse:collapse">
<tbody>
<tr>{header}</tr>
{rows}
</tbody></table></div><div><br></div>
<div>Be sure you arrive at least five minutes before your scheduled time;
if you are late, you will miss your slot and receive a zero.</div><div><br></div>
<div>Dr Kellogg</div>
</div>
"""

CELL = ('<td style="border:1px solid rgb(204,204,204);'
        'padding:2px 6px;vertical-align:bottom">{}</td>')
HEADER_CELL = ('<th style="border:1px solid rgb(204,204,204);'
               'padding:2px 6px;text-align:left">{}</th>')


# ---------------------------------------------------------------- team names

def normalize_team(section, team):
    """Return a canonical (section, team) key, e.g. ('3', '7') or ('HM1', 'H1')."""
    section = section.strip().upper()
    team = team.strip().upper()
    if section.isdigit():
        section = str(int(section))
    if team.isdigit():
        team = str(int(team))
        if section.startswith('HM'):
            team = 'H' + team
    elif re.fullmatch(r'H0*\d+', team):
        team = 'H' + str(int(team[1:]))
    return section, team


def display_name(key):
    """('3', '7') -> '003-07'; ('HM1', 'H1') -> 'HM1-H1'."""
    section, team = key
    if section.isdigit():
        section = section.zfill(3)
    if team.isdigit():
        team = team.zfill(2)
    return f'{section}-{team}'


def parse_signup_team(raw):
    """Parse a team name as students wrote it in the sign-up sheet.

    Accepts things like '003-7', '3-07', 'Team 003-07', '003 7', 'hm1-h1'.
    Returns a normalized key, or None if it can't be parsed.
    """
    s = raw.strip().upper()
    s = re.sub(r'^TEAM\s*', '', s)
    m = re.fullmatch(r'(HM\d+|\d+)\s*[-_/ ]\s*(H?\d+)', s)
    if not m:
        return None
    return normalize_team(m.group(1), m.group(2))


def load_teams(path):
    """Map normalized team key -> list of member email addresses."""
    teams = {}
    with open(path, newline='') as f:
        rows = list(csv.reader(f))
    # The header row is the one whose first cell is "Team".
    header_idx = next(i for i, r in enumerate(rows) if r and r[0].strip() == 'Team')
    header = rows[header_idx]
    for r in rows[header_idx + 1:]:
        row = dict(zip(header, r))
        if not row.get('Team', '').strip():
            continue
        if row.get('Notes', '').strip().upper().startswith('EXAMPLE ROW'):
            continue
        key = normalize_team(row['Section'], row['Team'])
        emails = []
        for i in range(1, 6):
            ucid = row.get(f'UCID {i}', '').strip()
            if ucid:
                emails.append(f'{ucid}@njit.edu')
            elif row.get(f'Member {i}', '').strip():
                print(f'WARNING: team {display_name(key)}: '
                      f'{row[f"Member {i}"]} has no UCID; not emailing them',
                      file=sys.stderr)
        if key in teams:
            print(f'WARNING: team {display_name(key)} appears twice in {path}',
                  file=sys.stderr)
        teams[key] = emails
    return teams


# --------------------------------------------------------------------- times

def parse_times(raw_times):
    """Convert the sheet's mixed time formats to minutes after midnight.

    Handles '9:00 AM', '1:10 PM', '14:10', and bare '9:10'. A bare 12-hour
    time takes the AM/PM of the most recent labeled time above it, and is
    bumped to PM if that would make it earlier than the previous slot.
    """
    result = []
    meridiem = 'AM'
    prev = 0
    for raw in raw_times:
        m = re.fullmatch(r'\s*(\d{1,2}):(\d{2})\s*([AaPp][Mm])?\s*', raw)
        if not m:
            raise ValueError(f'cannot parse time {raw!r}')
        h, mins, label = int(m.group(1)), int(m.group(2)), m.group(3)
        if label:
            meridiem = label.upper()
            h = h % 12 + (12 if meridiem == 'PM' else 0)
        elif h >= 13 or h == 0:
            meridiem = 'PM' if h >= 12 else 'AM'
        else:
            am = h % 12
            h = am + 12 if meridiem == 'PM' else am
            if h * 60 + mins < prev:
                h = am + 12
                meridiem = 'PM'
        t = h * 60 + mins
        result.append(t)
        prev = t
    return result


def format_time(t):
    h, m = divmod(t, 60)
    suffix = 'AM' if h < 12 else 'PM'
    return f'{(h - 1) % 12 + 1}:{m:02d} {suffix}'


# -------------------------------------------------------------- sign-up data

def parse_date(header, path):
    """Find the demo date (in the current year) from the sheet's
    "Slots on Thursday, December 10" header, or failing that from a
    filename like 12-10.csv."""
    year = datetime.date.today().year
    m = re.search(r'(?:(\w+),\s*)?([A-Za-z]+)\s+(\d{1,2})\b', header)
    if m:
        d = datetime.datetime.strptime(f'{m.group(2)[:3]} {m.group(3)} {year}',
                                       '%b %d %Y').date()
        weekday = m.group(1)
        if weekday and weekday.lower() != d.strftime('%A').lower():
            print(f'WARNING: the sheet says {weekday}, but {d} is a '
                  f'{d.strftime("%A")}', file=sys.stderr)
        return d
    m = re.search(r'(\d{1,2})-(\d{1,2})', os.path.basename(path))
    if m:
        print('WARNING: no date in the sheet header; using the filename',
              file=sys.stderr)
        return datetime.date(year, int(m.group(1)), int(m.group(2)))
    raise ValueError(f'cannot find the demo date in {path}')


def load_signups(path):
    """Return (date, {team key: [(minutes, instructor key), ...]}, ok)."""
    with open(path, newline='') as f:
        rows = list(csv.reader(f))

    date = parse_date(rows[0][0] if rows and rows[0] else '', path)

    slots = [r for r in rows[1:] if r and r[0].strip()]
    times = parse_times([r[0] for r in slots])

    signups = defaultdict(list)
    ok = True
    for r, t in zip(slots, times):
        team_raw = r[1].strip() if len(r) > 1 else ''
        whose = r[2].strip() if len(r) > 2 else ''
        if not team_raw:
            continue
        if whose not in INSTRUCTORS:
            print(f'ERROR: unknown instructor {whose!r} for slot {r[0]}',
                  file=sys.stderr)
            ok = False
            continue
        key = parse_signup_team(team_raw)
        if key is None:
            print(f'ERROR: cannot parse team name {team_raw!r} in slot {r[0]}',
                  file=sys.stderr)
            ok = False
            continue
        signups[key].append((t, whose))
    return date, signups, ok


# ------------------------------------------------------------ calendar invite

# Eastern time, as US daylight saving time has worked since 2007.
VTIMEZONE = """\
BEGIN:VTIMEZONE
TZID:America/New_York
BEGIN:DAYLIGHT
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
TZNAME:EDT
DTSTART:19700308T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
END:DAYLIGHT
BEGIN:STANDARD
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
TZNAME:EST
DTSTART:19701101T020000
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
END:STANDARD
END:VTIMEZONE"""


def ics_escape(s):
    return (s.replace('\\', '\\\\').replace(';', '\\;')
            .replace(',', '\\,').replace('\n', '\\n'))


def ics_fold(line):
    """Fold a content line to at most 75 octets per RFC 5545."""
    out, cur = [], ''
    for ch in line:
        limit = 75 if not out else 74  # continuation lines start with a space
        if len((cur + ch).encode('utf-8')) > limit:
            out.append(cur)
            cur = ''
        cur += ch
    out.append(cur)
    return '\r\n '.join(out)


def build_ics(team, date, slots, students, include_instructor=True):
    """One VEVENT per slot. UIDs depend only on the date, team and slot
    number, so re-running the script after a change updates the event
    instead of duplicating it (SEQUENCE increases with wall-clock time)."""
    now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    sequence = int(time.time()) // 60 - 29_000_000
    lines = ['BEGIN:VCALENDAR', 'VERSION:2.0',
             'PRODID:-//CS 490//Final demo invites//EN',
             'CALSCALE:GREGORIAN', 'METHOD:REQUEST', *VTIMEZONE.split('\n')]
    for i, (t, whose) in enumerate(slots):
        name, room, full_name, email = INSTRUCTORS[whose]
        start = datetime.datetime.combine(date, datetime.time(t // 60, t % 60))
        end = start + datetime.timedelta(minutes=DEMO_MINUTES)
        suffix = f'-{i + 1}' if i else ''
        lines += [
            'BEGIN:VEVENT',
            f'UID:cs490-final-demo-{date:%Y%m%d}-{team}{suffix}@njit.edu',
            f'SEQUENCE:{sequence}',
            f'DTSTAMP:{now}',
            f'DTSTART;TZID=America/New_York:{start:%Y%m%dT%H%M%S}',
            f'DTEND;TZID=America/New_York:{end:%Y%m%dT%H%M%S}',
            f'SUMMARY:{ics_escape(f"CS 490 final demo: Team {team} with {name}")}',
            f'LOCATION:{ics_escape(room)}',
            'DESCRIPTION:' + ics_escape(
                f'Final demo for CS 490 Team {team} with {name} in {room}. '
                'Arrive at least five minutes early.'),
            f'ORGANIZER;CN={ics_escape(ORGANIZER_NAME)}:mailto:{SENDER}',
            *(f'ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:'
              f'mailto:{a}'
              for a in dict.fromkeys(students + ([email] if include_instructor
                                                 else []))),
            'STATUS:CONFIRMED',
            'END:VEVENT',
        ]
    lines.append('END:VCALENDAR')
    return '\r\n'.join(ics_fold(l) for l in lines) + '\r\n'


# -------------------------------------------------------------------- emails

def format_date(date):
    return f'{date:%A}, {date:%B} {date.day}'


def build_email(key, date, slots, recipients, cc=CC, include_instructor=True):
    team = display_name(key)
    slots = sorted(slots)
    ics = build_ics(team, date, slots, recipients, include_instructor)
    date = format_date(date)
    first_time, first_whose = slots[0]
    name, room = INSTRUCTORS[first_whose][:2]

    text_rows = '\n'.join(
        f'    {format_time(t)}  with {INSTRUCTORS[w][0]} in {INSTRUCTORS[w][1]}'
        for t, w in slots)
    header = ''.join(HEADER_CELL.format(h) for h in ('Time', 'Instructor', 'Room'))
    html_rows = '\n'.join(
        '<tr>' + ''.join(CELL.format(html.escape(v)) for v in
                         (format_time(t), INSTRUCTORS[w][0], INSTRUCTORS[w][1]))
        + '</tr>'
        for t, w in slots)

    msg = EmailMessage()
    msg['From'] = SENDER
    # The demo instructor goes on the To line too, so that Gmail shows them
    # the invite card. They're dropped from Cc so they don't get it twice.
    to = list(dict.fromkeys(
        recipients + ([INSTRUCTORS[w][3] for _, w in slots]
                      if include_instructor else [])))
    cc = [c for c in cc if c not in to]
    msg['To'] = ', '.join(to)
    if cc:
        msg['Cc'] = ', '.join(cc)
    msg['Subject'] = (f'[CS 490] Your final demo: {date} at '
                      f'{format_time(first_time)} with {name} ({room})')
    msg['Date'] = formatdate(localtime=True)
    msg['Message-ID'] = make_msgid(domain='njit.edu')
    msg.set_content(TEXT_TEMPLATE.format(team=team, date=date, rows=text_rows))
    msg.add_alternative(
        HTML_TEMPLATE.format(team=html.escape(team), date=html.escape(date),
                             header=header, rows=html_rows),
        subtype='html')
    # Mail clients show the inline text/calendar part as an invite card;
    # the .ics attachment is a fallback for clients that don't.
    msg.add_alternative(ics, subtype='calendar', params={'method': 'REQUEST'})
    msg.add_attachment(ics.encode('utf-8'), maintype='application',
                       subtype='ics', filename='invite.ics')
    return msg


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('signups', help='sign-up sheet, e.g. 12-10.csv')
    parser.add_argument('teams', nargs='?', default='teams.csv')
    parser.add_argument('--test', metavar='ADDRESS',
                        help='send only the first email, only to ADDRESS')
    args = parser.parse_args()
    signup_path, teams_path = args.signups, args.teams

    teams = load_teams(teams_path)
    date, signups, ok = load_signups(signup_path)

    messages = []
    for key in sorted(signups, key=lambda k: min(signups[k])):
        if key not in teams:
            print(f'ERROR: team {display_name(key)} signed up but is not in '
                  f'{teams_path}', file=sys.stderr)
            ok = False
            continue
        if not teams[key]:
            print(f'ERROR: team {display_name(key)} has no UCIDs', file=sys.stderr)
            ok = False
            continue
        if len(signups[key]) > 1:
            print(f'WARNING: team {display_name(key)} signed up for '
                  f'{len(signups[key])} slots; listing all of them',
                  file=sys.stderr)
        messages.append(build_email(key, date, signups[key], teams[key]))
        if args.test:
            messages = [build_email(key, date, signups[key], [args.test],
                                    cc=[], include_instructor=False)]
            break

    for msg in messages:
        print('=' * 72)
        print(f"To: {msg['To']}\nCc: {msg['Cc'] or ''}\nSubject: {msg['Subject']}\n")
        print(msg.get_body(('plain',)).get_content())
        ics = msg.get_body(('calendar',)).get_content()
        ics = re.sub(r'\r?\n ', '', ics).split('BEGIN:VEVENT', 1)[1]
        for line in ics.splitlines():
            if line.startswith(('DTSTART', 'DTEND', 'LOCATION', 'SUMMARY')):
                print('  [invite] ' + line)
            elif line.startswith('ATTENDEE'):
                print('  [invite] ATTENDEE:' + line.split('mailto:')[1])

    print('=' * 72)
    print(f'{len(messages)} email(s) prepared for {format_date(date)}.')
    if not ok:
        print('There were ERRORs above; fix the sheet before sending.',
              file=sys.stderr)

    if not os.path.exists(PASSWORD_FILE):
        print(f'Dry run: {PASSWORD_FILE} not found, so nothing was sent.')
        return
    if not messages:
        return

    answer = input(f'Really send {len(messages)} email(s)? [y/N] ')
    if answer.strip().lower() not in ('y', 'yes'):
        print('Not sending.')
        return

    with open(PASSWORD_FILE) as f:
        app_password = f.read().strip()
    with smtplib.SMTP('smtp.gmail.com', 587) as smtp:
        smtp.ehlo()
        smtp.starttls()
        smtp.ehlo()
        smtp.login(SENDER, app_password)
        for msg in messages:
            smtp.send_message(msg)
            print(f"Sent: {msg['Subject']} -> {msg['To']}")


if __name__ == '__main__':
    main()
