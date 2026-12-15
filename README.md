![SEQTA Engage for Home Assistant](images/banner.png)

# SEQTA Engage for Home Assistant

Brings each child's school timetable from **SEQTA Engage** (the parent site many
Australian schools use) into Home Assistant: a calendar of every class, what
uniform to wear, the current and next class, and assignments that are due.

Unofficial. Not affiliated with or endorsed by SEQTA or Education Horizons.
It only reads; nothing is ever written to SEQTA.

> **Status: early release.** Built from a script that has run daily against one
> school. The Home Assistant side is new and has had little real-world use yet.
> Please open an issue with what you see at your school.

## What you get

![Timetable calendar and sensors in Home Assistant (mock-up with example data)](images/screenshot.png)

*Mock-up with made-up example data.*

Each child on your parent login becomes a device with:

| Entity | What it shows |
|---|---|
| `calendar.<child>_timetable` | Every class (double periods joined), an optional all-day summary such as "Sports uniform - Day A: Maths, English, PE", and assignments on their due date. On while a class is running. |
| `sensor.<child>_uniform` | "Sports uniform" or "Normal uniform" for today (wording is yours to change). Attributes give the next school day's uniform, for an evening reminder. |
| `sensor.<child>_cycle_day` | Today's timetable cycle day, e.g. "Day A". |
| `sensor.<child>_current_class` / `_next_class` | Subject, with room, teacher, period and times as attributes. |
| `sensor.<child>_classes_today` | Number of classes; the full list is in the attributes. |
| `sensor.<child>_next_school_day` | Date of the next school day, with its uniform, cycle day and classes. |
| `sensor.<child>_assignments_due` | Number of upcoming assignments; the list is in the attributes. |
| `sensor.<child>_latest_report` | Title of the newest school report, e.g. "2026 Semester 2". Changes when the school publishes one. Can copy every report PDF to a folder (such as a NAS) and to OneDrive (see below). |
| `sensor.<child>_latest_feedback` | Title of the newest marked assignment with teacher feedback. Filled in only when saving assignment feedback is switched on (see below). |
| `binary_sensor.<child>_school_day` | On when there are classes today. Off on weekends, holidays and pupil-free days. |
| `sensor.<child>_last_update` | When SEQTA last answered (diagnostic). |

A sibling who appears in SEQTA later is picked up automatically.

## Requirements

- Your school uses **SEQTA Engage** and you have a parent login with a
  **username and password**. Schools that only allow single sign-on (Microsoft,
  Google) are not supported: the integration tells you so during setup.
- Home Assistant 2026.12 or newer.

## Install

1. In HACS (or the Marketplace), search for **SEQTA Engage** and download it.
   (If it is not listed yet, add `https://github.com/jbyoll/ha-seqta-engage` as
   a custom repository of type **Integration** first.)
2. Restart Home Assistant.
3. **Settings > Devices & services > Add integration > SEQTA Engage.**
4. Enter the address you use to open SEQTA Engage (for example
   `engage.myschool.edu.au`), your username and your password.

## Options

**Settings > Devices & services > SEQTA Engage > Configure**

| Option | Default | Notes |
|---|---|---|
| Read the timetable this far ahead | 120 days | SEQTA returns nothing for terms not published yet. |
| Check SEQTA every | 6 hours | Timetables change rarely. |
| Classes that need the sports uniform | Physical Education, Phys Ed, PE, Sport, Sports | Whole words, so "PE" does not match "Performing Arts". Empty turns the check off. |
| Wording for a sport day / other day | Sports uniform / Normal uniform | |
| Add an all-day summary to the calendar | on | |
| Period time fixes | empty | See below. |
| Save school reports to a folder | off | A folder under `/media`, such as a NAS share. See below. |
| Copy school reports to OneDrive | off | Pick your OneDrive account. See below. |
| OneDrive folder for reports | School Reports | |
| Save assignment feedback to a folder | off | See below. |
| OneDrive folder for assignment feedback | off | Needs the OneDrive account. See below. |
| Calendar link for Apple, Outlook or Google | off | A private link per child to subscribe to. See below. |
| Write the timetable into each child's iCloud calendar | off | For a child with no iPad or Mac. Asks for each child's Apple Account. See below. |

### When SEQTA shows the wrong times

Some schools enter loose times for some periods (for example a homegroup that
"runs" all morning). Give the real times, one period per line. The period name
is the `period` attribute of the class sensors.

```
Home Group am (J) = 08:40-08:55
Period 1 (J) = 08:55-09:45
Period 2 (J) = 09:45-10:35
```

### Saving school reports

Every report PDF SEQTA lists can be copied to a folder, to OneDrive, or both.
Each report is copied once per destination, named like
`2026 Semester 2 - Y06 (2026-12-10).pdf`, with a subfolder for each child.
Switching a destination on copies the existing reports too; new ones follow
at the next check.

- **Folder (for example a NAS).** Add the share to Home Assistant first under
  Settings > System > Storage with usage **Media**; it appears as
  `/media/<name>`. Enter that path under Configure. If the share is offline
  when a report arrives, the copy waits and retries every 15 minutes.
- **OneDrive.** Set up Home Assistant's own **OneDrive** integration first,
  then pick that account under Configure. Files go to
  `Apps/Home Assistant/School Reports/<child>/`. The PDF passes through a
  temporary file in the media folder that is deleted straight after the upload.

The `latest_report` sensor's attributes show, for each destination, the path
of the newest report, how many reports have been copied, and the last error
if any.

### Saving assignment feedback

When a teacher releases feedback on a marked assignment, the integration can
save it as a small web page: the title, subject, due date and the teacher's
written comment. The file opens in any browser and prints cleanly. Files are
sorted by the due date's year and week, then by child:

```
assignments/2026/Week 42/Sam/English - Persuasive writing.html
```

Give a folder, a OneDrive folder, or both under Configure. Everything SEQTA
still lists is saved on the first pass, which makes a few hundred small
requests in the background; after that only the two newest terms are checked.
SEQTA's own grades, rubrics and attached task sheets are not saved yet.

### Timetable in Apple, Outlook or Google Calendar

Turn on **Calendar link for Apple, Outlook or Google** under Configure. The
next page shows a private link for each child (it is shown again each time
you open Configure). Subscribe to it:

- **iPhone or iPad:** Settings > Apps > Calendar > Calendar Accounts > Add
  Account > Other > Add Subscribed Calendar, with **iCloud** as the account.
  On a Mac: File > New Calendar Subscription.
- **A child's Apple Watch:** subscribe on a device signed in to the child's
  own Apple Account (their iPad), with iCloud as the account. iCloud fetches
  the feed and sends it to the watch. No such device? Use the iCloud option
  below instead.
- **Outlook:** Add calendar > Subscribe from web.
- **Google Calendar (web):** Other calendars > + > From URL.

The feed holds the same events as the Home Assistant calendar: classes,
the day summary and due dates, from 60 days back to the end of what SEQTA
has published.

Things to know:

- **Home Assistant must be reachable from the internet.** Apple, Outlook and
  Google fetch the link from their own servers, so it needs Home Assistant
  Cloud remote access or an external URL (Settings > System > Network).
  Without one, the links only work on your home network, and Configure says so.
- **The link is the password.** Calendar apps cannot sign in, so anyone with
  a link can read that child's timetable (subjects, rooms, teachers). If a link
  leaks, tick **Replace the links** in Configure; the old links stop working.
  Turning the option off stops them too.
- **Updates are not instant.** Apple re-reads the feed about every hour;
  Outlook and Google take several hours, sometimes a day.

### Timetable straight into a child's iCloud (no iPad needed)

Subscribing needs a device signed in to the child's Apple Account. If there
is none (only an Apple Watch, or the iPad is broken), Home Assistant can write
the timetable into the child's iCloud itself. iCloud then sends it to their
iPhone and Apple Watch within minutes, and alerts work.

1. Sign in as the child at [account.apple.com](https://account.apple.com),
   open **Sign-In and Security > App-Specific Passwords** and make one called
   Home Assistant. Child accounts can make them; it needs the account's
   two-factor sign-in.
2. Under **Configure**, tick **Write the timetable into each child's iCloud
   calendar**. Home Assistant then asks, child by child, for the Apple Account
   email, that password, and a calendar name (default **Timetable**). Leave the
   email empty to skip a child. The login is checked before it is saved.

Things to know:

- **What it can reach.** An app-specific password opens the child's whole
  iCloud account, not just Calendar. It is kept in Home Assistant only, never
  logged, and can be revoked at account.apple.com at any time. Changing the
  Apple Account password revokes it too; Home Assistant then shows a Repairs
  warning until a new one is entered.
- **Only its own events.** Each event Home Assistant writes carries a marker.
  Events typed into that calendar by hand are never changed or removed.
- **Updates** follow each SEQTA check (every 6 hours by default); only events
  that changed are sent.
- **Using another sync tool already?** Pick a different calendar name, or turn
  the other one off, or every class shows twice.

## Example: morning announcement

```yaml
automation:
  - alias: "School: what to wear"
    trigger:
      - platform: time
        at: "07:00:00"
    condition:
      - condition: state
        entity_id: binary_sensor.sam_school_day
        state: "on"
    action:
      - service: tts.speak
        target:
          entity_id: tts.home_assistant_cloud
        data:
          media_player_entity_id: media_player.kitchen
          message: >-
            Sam, it's {{ states('sensor.sam_cycle_day') }}.
            Wear your {{ states('sensor.sam_uniform') | lower }}.
            First up is {{ states('sensor.sam_next_class') }}.
```

## Good to know

- **Privacy.** Your password is stored in Home Assistant and sent only to your
  school's SEQTA site, over HTTPS. No other service is contacted, except
  Apple's iCloud when the iCloud option is on. The calendar link, when turned
  on, lets anyone who has it read that child's timetable.
- **SEQTA has no official parent API.** This uses the same calls as the Engage
  web page, so a SEQTA update can break it.
- **Outages.** If SEQTA is down, the entities keep showing the last timetable;
  check "Last update" to see how old it is. If a reply suddenly lists far fewer
  school days than before, it is ignored (up to three times in a row) in case
  SEQTA sent an incomplete answer.
- **Assignments** use field names taken from another open-source client and
  have not been checked against real data yet. A problem there never affects
  the timetable.

## Development

`api.py`, `model.py` and `ics.py` do not import Home Assistant, so the tests need only
Python and aiohttp:

```
python -m unittest discover -s tests -v
```

## Credits

The sign-in sequence follows
[geoffwatts/schoolkid-engage](https://github.com/geoffwatts/schoolkid-engage) (MIT).

## License

MIT. See [LICENSE](LICENSE).
