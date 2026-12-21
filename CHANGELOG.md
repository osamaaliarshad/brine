# Changelog

## [0.11.1] - 2026-12-21

- **A click anywhere on a Fleet table row opens the minion**, not only its name. Links in the
  row still do their own thing, and selecting text (to copy an address) doesn't navigate.

## [0.11.0] - 2026-12-18

- **Template fields can be dropdowns.** A template's `fields:` gives a `{{ name }}` field either
  `states: <directory>`, the states in that directory of the master's file roots (read each
  time, so the list follows the repo), or `choices: [...]`, a fixed list. If the master's files
  can't be read, the field is free text again. See `config.example.yaml`.

## [0.10.4] - 2026-12-18

- **The "caught up N return(s)" log line counts only real misses.** On each reconnect brine
  replays its newest grains answers from the job cache; a minion whose grains are already as
  new as that answer is now skipped instead of counted.

## [0.10.3] - 2026-12-18

- **Grains answered while salt-api's event stream was down are no longer lost.** brine asks
  the fleet for grains once per refresh, and a reconnect doesn't ask again (so a proxy closing
  the stream often doesn't flood the fleet); answers that came during the outage waited for
  the next refresh. On reconnect, brine now takes the answers to its newest grains asks from
  the master's job cache, as 0.10.2 does for commands and package reads. Older answers never
  replace newer grains.

## [0.10.2] - 2026-12-17

- **No more lost results after salt-api's event stream drops.** A return that came while the
  stream was down was lost for good when brine already knew the job: a command's result, a
  catch-up run's answer, or brine's own package and check reads (those were asked again only
  10 minutes later). On reconnect, brine now takes them from the master's job cache, as if
  they'd come live. This was also why the Salt 3006 demo tests failed now and then in CI.

## [0.10.1] - 2026-12-17

- **Fleet: no Refresh button beside Columns.** It only reloaded what brine already had, which
  the live stream keeps current anyway, and it looked like it asked the minions. To ask Salt,
  use **Check now** (presence), or a minion's Refresh grains and Read now.

## [0.10.0] - 2026-12-17

- **Retirement watches (Fleet › Retirements).** Watch a package you're removing, with a Salt
  state that purges it, say, on a nodegroup or a glob of minions. brine shows which minions still
  have it and at what version, and which haven't had their packages read since the watch began.
  Once none has it and each has had a full read since, the watch is done: its card turns green
  and an issue says the state that removes it can go. Operators add and delete watches (also
  `/api/inventory/watches`); both go in the audit log. Worked out from the package inventory
  brine already keeps; a nodegroup's members come from the master's cache.

## [0.9.2] - 2026-12-17

- **Minion › Timeline says what each stretch was:** "offline for 16h 58m", "online for 4h 55m",
  instead of "lasted", which read as how long the minion was online whichever the row.
- **Fleet: no Run command button in the page header.** Run is in the sidebar, and each
  nodegroup still has its own.

## [0.9.1] - 2026-12-16

- **Jobs: a re-sync row now includes the master's own `aqua.sync` runner job,** instead of
  that job showing as a row of its own beside every run. The salt repo's `aqua.sync` now uses
  its runner jid as the run id (aquasatellite/salt#6); runs from before that stay as they were.
  The row is named after the run's minion even when the runner is all a filter matches.
- **Fleet: pressing Refresh is plain to see.** The button shows pressed and the icon spins for
  at least a full turn, even when the refetch is over at once. With reduced motion it keeps the
  colour and doesn't spin.

## [0.9.0] - 2026-12-16

- **The jobs list no longer fills with `saltutil.find_job`.** The master sends one every 10 s
  to ask whether a slow job (a `sync_all` on a busy minion, say) is still running; each showed
  up as its own job. brine now skips them, like the master's `test.ping` polls.
- **Jobs: a re-sync run is one row.** The master's `aqua.sync` reactor starts up to five jobs
  on a minion each time (`saltutil.sync_all` through `state.apply`); they now show as one row,
  "Re-sync encore · connect · 5 jobs", that opens to list them. The row's result is the
  `state.apply`'s: what it changed, that it failed, or that it's still running. brine reads the
  run from the jobs' Salt metadata (`aqua_sync`, `reason`); the API's jobs list gives each run
  as one entry with its jobs under `sync`, and never splits one across pages.
- **Fleet › Nodegroups:** each nodegroup has a Run command button, for those who may run
  commands. It opens Run with the nodegroup as the target.
- **Fleet: Check now** beside "Presence checked …" checks which minions are online straight
  away, as the presence poll does, instead of waiting for the next poll. Open to every role,
  like Read now. With presence events, it asks `minions.connected`, the same check.

## [0.8.2] - 2026-12-16

- **Fleet › Columns:** drag a grain, package or check to where you want it, instead of moving
  it one place at a time with arrows. Works with touch too; from the keyboard, focus its grip
  and use the up and down arrow keys.

## [0.8.1] - 2026-12-12

- **Live updates no longer wait for the job backfill.** On startup and after every reconnect,
  brine imported up to 200 jobs from the master's job cache, one at a time, before handling a
  single event: a command's results, presence and grains could lag by minutes on a busy master.
  The backfill now runs beside the event stream. This was also the flaky Salt 3006 demo test.

## [0.8.0] - 2026-12-11

- **Comparing two minions** (Grains, and Packages) says how much matched too: "4 differences ·
  72 grains the same on both". What matches is listed under the differences, folded, in
  "The same on both"; the filter applies to it as well. The API's comparison has a new `same`
  list beside `differences`.

## [0.7.1] - 2026-12-11

- **Fleet › Grains & packages:** the list on the left no longer spills over the values beside it
  when a grain or package name is long; long names are cut short with "…" instead.

## [0.7.0] - 2026-12-10

- **States is just the state files now.** The Top file tab is gone, with `GET /api/states/top`;
  which states a minion gets, and what a run would change, show on its `state.apply test=True`
  job. brine no longer needs `state.show_top$` in its ACL (leaving it there is harmless).
- **Docs** catch up with recent releases: Refresh grains, comparing grains, the job page's
  state changes, the Fleet address, the master's version, and Cloudflare Access sign-in. The
  States screenshots still show the old Top file tab.

## [0.6.1] - 2026-12-10

- **Job page:** a file's diff in color (added lines green, removed red, the rest muted), and
  old → new changes as a list: packages (`""` reads "(not installed)") and file.serialize's
  diff (`<_null_>` reads "(not set)").

## [0.6.0] - 2026-12-10

- **State runs say what each state changed, or would:** a job's state table now shows each
  state's ID as its title (function, name and SLS under it), Salt's whole comment in monospace,
  cmd.run's command and a file's diff as code, and other changes (new files, package versions)
  as a tree. In test mode every state that would change says so, including those where only
  the comment says what (pip.installed, service.running, group.present).

## [0.5.3] - 2026-12-09

- **Shell scripts in color** in States › Files (`.sh`, `.bash`, or a `#!` line naming a shell):
  comments, keywords, variables, strings and function names.

## [0.5.2] - 2026-12-08

- **Grains tab:** the minion's own grains sit under an "All of <minion>'s grains" heading, apart
  from how the fleet differs above them.

## [0.5.1] - 2026-12-08

- **Comparing grains reads as one list:** what both report but differently, then what only one
  reports, each under a heading. The minion's own grains no longer follow the comparison
  (they read as part of it), and the filter box filters the differences.
- **How the fleet differs** replaces a comparison instead of opening below it, on Grains and
  Packages.

## [0.5.0] - 2026-12-08

- **Compare grains** on a minion's Grains tab, as on Packages: with another minion, or how the
  whole fleet differs from it. Grains every machine has its own of (id, host names, addresses,
  machine IDs) are left out.
- **Python in color** in States › Files (custom grains, beacons and modules), like YAML already was.

## [0.4.1] - 2026-12-05

- **A minion's address** is now where the master sees it connect from (`manage.alived
  show_ip`, already in brine's ACL), kept when it goes offline. Without one, brine picks from
  `ip4_interfaces`, skipping Docker, container and VM bridges and loopback, instead of the
  first `fqdn_ip4` (often the Docker bridge, 172.17.0.1).

## [0.4.0] - 2026-12-05

- **Refresh grains** on a minion's page (operators and admins, online minions only): the
  minion re-reads its grains, custom grain modules included, and brine stores them at once.
  brine's Salt account needs `saltutil.refresh_grains$`; see docs/permissions-and-salt-acl.md.

## [0.3.1] - 2026-12-04

- **Sign-ins and sign-outs through Cloudflare Access reach the audit log.** brine records
  `auth.login` once per Cloudflare session (not on every request, and not again after a
  restart), and `auth.logout` with the email Cloudflare signed onto the request.

## [0.3.0] - 2026-12-04

- **The Salt master's version** shows in Settings › Server, and Issues flags minions on another
  version than the master: newer as a warning (a minion newer than its master isn't supported),
  older as information. Without `manage.versions` in brine's ACL, Issues still flags minions that
  differ from most of the fleet.

## [0.2.0] - 2026-12-02

Sign-in through Cloudflare Access, and fixes for Salt 3008.6 and 3006.31, found running brine
next to a real master.

- **Sign-in through Cloudflare Access** (`auth.provider: cloudflare_access`): behind a
  Cloudflare Access application, brine checks the identity Cloudflare signs onto each request,
  so people sign in once. See docs/oidc-providers.md.
- **Event stream on Salt 3006.31, 3007.18 and 3008.6:** salt-api now refuses it without
  `'@events'` in the account's ACL. The documented ACL and the demo include it, and when it's
  missing, Issues says exactly what to add.
- **Key fingerprints that match the minion's on Salt 3008:** 3008's `key.finger` hashes keys
  differently from the minion, so the fingerprint brine showed never matched
  `salt-call --local key.finger`. brine now computes the minion's kind on every version; add
  `key.print$` to its ACL (docs/permissions-and-salt-acl.md). The robots guide also says how to
  get a `master_finger` that 3008 minions accept.
- **A clear error when brine can't write its database,** as with a root-owned host folder
  bind-mounted at `/data`: it says to `chown 10001` the folder.
- **Salt on robots:** pin the exact Salt release for a fleet.

## [0.1.0] - 2026-10-22

The first release: a web UI for an existing salt-master and salt-api, covering what SaltGUI does,
plus sign-in, history, an audit log, catch-up runs, and what's installed on each minion.

- **Fleet:** every minion online, stale or offline with last seen, any grains as columns, the
  spread of any grain across the fleet, nodegroups.
- **Minion pages:** grains with when they were collected and their history, jobs, an online and
  offline timeline, and pillar (masked), beacons, schedules and mine asked live.
- **Packages and checks:** what each minion has installed, from its own package manager, plus
  your own checks for anything else (container images, binaries in `/opt`), kept over time. See
  which minions have which version, or don't have it, add any package or check as a column, and
  see each change with the job it was found after, when brine can tell. Compare a minion with a
  golden one, or the whole fleet with it.
- **Jobs:** history kept in brine's database, each minion's latest state run, and a page per job
  with state-by-state results, Run again, and stop or kill.
- **Run:** commands like the salt CLI, showing the exact minions they'll reach before anything
  runs; a per-role allowlist; templates (including SaltGUI's `saltgui_templates`) with fill-in
  fields; shareable links.
- **Catch-up runs:** minions that are offline get a command when they're back, one at a time,
  for up to 7 days, cancellable.
- **Orchestrations:** every orchestration step by step, including ones that take pillar at run
  time; running them records each step's job under the person who ran it.
- **Issues:** what needs a human, most serious first. Mark one as read and it's out of your way
  until it changes; once it's fixed it's gone, and if it comes back it's new.
- **States** (the top file grouped by folder, and the state files, colored as in an editor),
  **Automation** (every schedule and beacon), **Events** (the live event bus and reactors).
- **Keys:** accept, reject and delete, for admins, with a fingerprint check and a typed name.
- **Sign-in and roles:** any OIDC provider (Google, Okta, Microsoft Entra, Keycloak, GitHub via
  Dex); viewer, operator and admin by email pattern; an audit log.
- **Light and dark themes,** following the system or your choice.
- **Runs anywhere that can reach salt-api:** one Docker image (amd64 and arm64), SQLite or
  PostgreSQL, tested end to end against Salt 3006, 3007 and 3008.
