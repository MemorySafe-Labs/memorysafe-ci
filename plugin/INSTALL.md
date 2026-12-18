# MemorySafe 0.5.5 — Installation

MemorySafe keeps durable memories in one local SQLite database on your own computer, with a
private dashboard at `http://127.0.0.1:8765/dashboard`. Claude Code, Claude Desktop and Codex
all share that one database. Nothing is uploaded, unless you choose "In my cloud account" on
the dashboard and sign in; then the memories your assistants save and search live in your own
account at memory.memorysafe.ca, the ones already here stay here, and the dashboard says so.

## macOS, Linux and Windows

### One install, every assistant

Install MemorySafe in whichever assistant you use most, using its section below. Then open
<http://127.0.0.1:8765/dashboard>. It finds the other assistants on this computer and asks once
whether to connect them to the same memory. Say yes and it connects them, each through its own
installer, and connects any you install later too. Remove MemorySafe from one of them later and
it stays removed. Claude Desktop asks you to confirm extensions yourself, so for it the
dashboard's **Connect your assistants** panel shows the one step to take.

From a terminal, `memorysafe connect` shows the same list and changes nothing; add `--apply`
to connect them:

```bash
~/.local/share/MemorySafe/bin/memorysafe connect --apply                   # Linux
~/Library/Application\ Support/MemorySafe/bin/memorysafe connect --apply   # macOS
%LOCALAPPDATA%\MemorySafe\bin\memorysafe.cmd connect --apply                # Windows
```

Or ask your assistant to connect MemorySafe to your other assistants.

### Claude Code

Needs the `claude` command-line tool, which the Claude desktop app does not include. If
`claude --version` doesn't answer in a terminal, install it first:

On macOS and Linux:

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

On Windows, in PowerShell:

```powershell
irm https://claude.ai/install.ps1 | iex
```

On Windows, open a new terminal afterwards. If `claude` still isn't found, the installer's last
lines say how to add it to your PATH. Then:

```bash
claude plugin marketplace add MemorySafe-Labs/memorysafe-plugin
claude plugin install memorysafe@memorysafe
```

Restart Claude Code, run `/mcp`, and confirm `memorysafe` is connected with thirteen tools.

### Codex

```bash
codex plugin marketplace add MemorySafe-Labs/memorysafe-plugin
codex plugin add memorysafe@memorysafe
```

Codex asks you to trust the plugin's hook before running it. MemorySafe works without it:
the hook only makes automatic capture fire more reliably once you turn that on.

### Other MCP clients

Cursor, VS Code, Windsurf and anything else that speaks MCP can use the same memory. They
take a command to launch, and MemorySafe keeps one at a fixed path in your data folder,
rewritten on every start so it follows updates:

```
~/.local/share/MemorySafe/bin/memorysafe-mcp                   # Linux
~/Library/Application\ Support/MemorySafe/bin/memorysafe-mcp   # macOS
%LOCALAPPDATA%\MemorySafe\bin\memorysafe-mcp.cmd               # Windows
```

Most clients take a block like this, with the path spelled out in full (on Windows, with
doubled backslashes, as JSON requires):

```json
{
  "mcpServers": {
    "memorysafe": {
      "command": "/Users/you/Library/Application Support/MemorySafe/bin/memorysafe-mcp"
    }
  }
}
```

It needs MemorySafe installed in one of the three assistants above first: the command runs
that plugin's launcher, so it is created the first time one of them starts. These clients
are not in the dashboard's **Connect your assistants** panel, which only connects
assistants it can install into.

### Claude Desktop

Download
[memorysafe-claude-desktop.mcpb](https://github.com/MemorySafe-Labs/memorysafe-plugin/releases/latest/download/memorysafe-claude-desktop.mcpb),
then in Claude Desktop choose it from **Settings → Extensions → Advanced settings → Install
Extension…**. Leave the data folder empty so Claude Desktop shares the same store. Don't
double-click the file: on some computers Windows opens it in Notepad, and saving it from there
breaks it.

Then restart Claude Desktop and open <http://127.0.0.1:8765/dashboard>. If it loads,
MemorySafe is installed.

### The first start

You do not need Python, on any platform. The first time an assistant starts MemorySafe, it
downloads uv from GitHub, a Python build through uv, hash-pinned packages from PyPI, and the
tokenizer data it counts tokens with, all into the MemorySafe folder. That takes a minute or
two. While it runs, <http://127.0.0.1:8765/dashboard> shows each step, and it turns into your
dashboard when setup finishes. The assistant connects straight away, and if you ask for
something before setup has finished, it tells you which step it is on. After that, nothing
leaves this computer, unless you connect another assistant to MemorySafe: that assistant's
own installer then downloads the plugin from GitHub. The one request MemorySafe makes on its
own is a weekly check for a new version, described under Updates below; it holds no memory
content and nothing that identifies you.

On a network that blocks GitHub, set `MEMORYSAFE_UV` to the full path of a uv you already
have, or `HTTPS_PROXY` to your proxy.

### Updates

Both marketplaces update the plugin on their own. An update rebuilds the runtime only when
MemorySafe's dependencies change.

Once a week MemorySafe checks whether a new version has been released. It downloads a small
file holding the version number from the latest release of `MemorySafe-Labs/memorysafe-plugin`.
The request carries no account, no device identifier, no installed version and nothing from
your memories; GitHub sees the internet address it came from, as any website does. GitHub
counts the download, and MemorySafe Labs sees only the weekly total, which tells how many
copies are in use and nothing about who. A computer that is offline is simply asked again a
week later.

When a newer version exists, your assistant tells you, at most once a day, and asks before
updating. The dashboard and `memorysafe doctor` show the same notice. To update yourself:

```bash
claude plugin marketplace update memorysafe && claude plugin update memorysafe@memorysafe   # Claude Code
codex plugin marketplace upgrade memorysafe && codex plugin add memorysafe@memorysafe      # Codex
```

For Claude Desktop, download the new `memorysafe-claude-desktop.mcpb` from the
[release page](https://github.com/MemorySafe-Labs/memorysafe-plugin/releases/latest) and
install it under **Settings → Extensions → Advanced settings → Install Extension…**. Restart
the assistant afterwards. Your memories and settings carry over.

To switch the check off, use the switch at the foot of the dashboard, or set
`MEMORYSAFE_UPDATE_CHECK=0`. While it is off, no request is made.

### Installed MemorySafe by hand before?

The earlier installers registered MemorySafe directly. With the plugin as well, every tool is
listed twice. Ask your assistant to check MemorySafe: it will offer to remove the old
registration and show you the change first. Or, from a terminal:

```bash
~/.local/share/MemorySafe/bin/memorysafe migrate --apply                   # Linux
~/Library/Application\ Support/MemorySafe/bin/memorysafe migrate --apply   # macOS
%LOCALAPPDATA%\MemorySafe\bin\memorysafe.cmd migrate --apply                # Windows
```

Leave off `--apply` to see what it would change. Each file it edits is backed up first. Your
memories are never touched.

### Removing MemorySafe

```bash
~/.local/share/MemorySafe/bin/memorysafe uninstall                  # Linux
~/Library/Application\ Support/MemorySafe/bin/memorysafe uninstall  # macOS
%LOCALAPPDATA%\MemorySafe\bin\memorysafe.cmd uninstall              # Windows
```

It lists everything MemorySafe put on this computer, with sizes, and changes nothing without
`--apply`. Plugins leave through each assistant's own installer; the private runtime, the local
state, the assistants' caches and any hand-written registration go too.

**Your memories stay** unless you add `--purge`. A purge copies the database to your home folder
first and prints where it went. Claude Desktop asks you to confirm what its extensions do, so
removing that one stays with you: **Settings → Extensions → MemorySafe**. Restart each assistant
afterwards.

## If something looks wrong

Ask your assistant: **"Check MemorySafe."** It runs the read-only doctor and walks you through
what it finds. From a terminal, `memorysafe doctor` (at the paths above) gives the same report.

To send a report, use **Report a problem** in the dashboard. It asks what went wrong, saves a
report file to your Downloads folder, and opens an email to contact@memorysafe.ca: attach the
file and press Send. The file holds status, counts, sanitized error signatures and your
description. It contains no memory contents, no conversation history and no keys, and nothing is
sent until you send the email.

## Automatic saving

Automatic mode is opt-in. Ask: **"Turn on MemorySafe automatic mode."** The assistant
recognises and submits each durable candidate itself, and in Claude Code and Codex a hook
reads the message you just sent, on this computer, to save a plainly stated preference.
MemorySafe keeps no copy of your conversations. On Windows there's no prompt-time hint nudging
the assistant to catch a candidate on its own yet, so it works best there when you ask for
something to be remembered.

## Where your data lives

- macOS — `~/Library/Application Support/MemorySafe/data/memorysafe.sqlite3`
- Linux — `~/.local/share/MemorySafe/data/memorysafe.sqlite3`, or under `$XDG_DATA_HOME/MemorySafe`
- Windows — `%LOCALAPPDATA%\MemorySafe\data\memorysafe.sqlite3`

Do not copy or move the database while MemorySafe is running.

## What changed in 0.5.5

**Tell automatic capture what never to keep.** Say to your assistant "don't keep anything about my pets", "nothing about my health" or "don't remember my ex", and automatic capture leaves out anything on that topic from then on, in every assistant that uses this memory. From a terminal, `memorysafe rules` lists your rules, `memorysafe rules --add "my pets"` adds one and `memorysafe rules --remove pets` takes it away. A rule doesn't touch memories already stored: it says how many match, so you can forget them. Memories you ask an assistant to save are still saved. MemorySafe now has thirteen tools.

## What changed in 0.5.4

**Automatic capture refuses more things it promised never to keep.** When automatic capture is on, it now leaves out a phone PIN, a door, gate or garage code, a lock or mailbox combination, a citizenship or birth certificate number, and more health facts, such as a cough you have, a medicine you take, a physiotherapist you see or a doctor's appointment. Sentences that only look like these, such as "a combination of factors" or "pin the MCP version", are still saved. Memories you ask an assistant to save are unchanged.

## What changed in 0.5.3

**One look, in MemorySafe's own colours.** The dashboard, the Setup page and the small panel inside your assistants now use only MemorySafe's blues on navy. The bright green, purple, pink and orange are gone: "Connected" and "On" are sky blue, and warnings and errors keep their own soft colours. The MemorySafe logo is at the top of the dashboard. The pages stay dark, so a dark page is still this computer and a light one is your cloud account. Nothing about how MemorySafe works has changed.

## What changed in 0.5.2

**A dashboard that starts with the two things to do.** The top of the dashboard is now two steps: connect your assistants, then choose where your memories live, on this computer or in your cloud account. Your memories, the numbers and the token detail follow, as before. The dashboard and the Setup page use the colours and type of memorysafe.ca and stay dark, so a dark page is this computer and a light one is your cloud account.

**"Cloud" where it said "hosted".** The online service is MemorySafe Cloud. The dashboard, the sign-in messages, the health check and this guide now say "your cloud account". Nothing about how it works has changed.

**Terms of Use and Privacy Policy 0.4.** They no longer describe a beta. The Terms say that plans apply only to a MemorySafe account: memories on this computer are free, with no plan and no limit. The Privacy Policy describes the two hooks that run on this computer in Claude Code and Codex, and how to erase a memory for good. The software stays open source under the Apache License 2.0 and accepting the Terms stays optional. If you accepted an earlier version, the dashboard says they changed and Setup shows them again; nothing stops working.

## What changed in 0.5.1

**No console windows on Windows.** The first start opened several console windows, and an empty one titled `python.exe` came back every time Claude Desktop started; closing it could stop MemorySafe. Everything MemorySafe starts in the background now runs with no window.

**Claude Desktop shows as connected once its extension is installed.** The dashboard and the doctor could say "one step left" for Claude Desktop while its extension was the one serving the page. The extension now says which app started it.

**One memory for the Claude desktop app and Claude Code in a terminal on Windows.** The Claude desktop app from the Microsoft Store keeps its MemorySafe folder inside its own app storage. Claude Code in a terminal now uses that same store when it has none of its own, rather than starting an empty one.

**A first look at the dashboard that shows what you have.** Until your memories save more context than MemorySafe's tools cost, the top of the dashboard shows how many memories it holds and from about how many the savings begin, not a cost in tokens. The badge under Automatic capture says when a memory was last saved ("Saved today", "Nothing saved yet"), not "Capturing", which read as if automatic capture were on. An empty store has no health score, so saving the first memory no longer lowers it, and the health check says "empty". Choosing "On this computer" says nothing about signing out when nothing was signed in.

## What changed in 0.5.0

**One choice of where your memories live.** The dashboard has one setting: on this computer, or in your cloud account. Choosing the account and signing in once makes every connected assistant on this computer read and save there; the memories already on this computer stay where they are and are no longer read or changed. Choosing this computer again signs out. A move file downloaded from the account page can be imported from the dashboard, which is the way back.

**Erase for good.** `memorysafe erase <memory id> --confirm` deletes a memory, the older versions it replaced and their history, rewrites the store's file so the text is no longer in it, and leaves a receipt with counts and no text. `memorysafe erase --everything "erase everything"` removes the whole store from this computer. Forget is unchanged: it takes a memory out of recall and keeps it. Assistants cannot erase.

**Fewer one-off instructions kept as preferences.** The prompt hook no longer saves an instruction for one piece of work ("don't add tests yet", "never mind") as a standing preference. More key and token formats are refused, and a number beside the word "drive" or "way" is no longer taken for a street address.

**The right lines at the start of a session.** The dozen lines a new session receives are now your safety notes and preferences first, then who you are, then decisions, with the ones that have come up most ahead of the rest. Until now they were the most recently touched decisions.

**Search.** A search weighs a word by how few memories hold it, returns nothing for a question about a name it has never heard, and returns fewer, shorter results. When an assistant saves a memory it can add a few other words the memory might be searched by, so a search in different words still finds it. Memories saved before this release have none.

**Search words are not kept.** A search used to be written to the history word for word. Only the count is kept now.

**What a session starts with, and what the health check returns.** A memory that looks like a key, a card number or someone's contact details is never among the lines a new session receives, even if you asked for it to be remembered; a search still finds it. A health detail is among them only when you saved it as a safety note. The health check an assistant runs now returns short excerpts, not whole memories.

**The store is yours alone to read.** The data folder, the store and its snapshots are readable only by your own account on this computer.

**In hosted mode the hooks leave this computer's file alone**, and a save your account may already have made is reported as "may or may not have been saved" instead of "not changed".

**`memorysafe plan`** shows how many memories the store holds. Local storage has no limit in this release.

## What changed in 0.4.32

**Open source, with nothing to accept.** The plugin and every build of it (Claude Code and Codex plugin, Claude Desktop extension) are under the Apache License 2.0, and the manifests now say so: the listing showed "Proprietary beta". The Claude Desktop extension now carries LICENSE, NOTICE and TRADEMARKS.md. The Terms of Use (0.3) cover only the optional beta programme and its services, and say the licence prevails. On the setup page, joining the beta programme is optional: leaving the box unticked saves your choices instead of stopping setup, and ChatGPT can be connected either way. A short trademark policy says what the MemorySafe name may be used for without asking.

**Also in this release (prepared as 0.4.31, never published on its own):** memories keep their line breaks, as described below.

## What changed in 0.4.31

**Memories keep their line breaks.** A memory saved with a list, a heading or several paragraphs now keeps its lines; until now every memory was flattened to one line. The dashboard and the `memorysafe` command show the lines. Duplicate detection, conflicts and protection judge the text exactly as before. Automatic capture still saves one sentence per fact. Memories saved before this release stay on one line until an assistant saves them again with their lines.

## What changed in 0.4.30

**A plainly stated preference is saved without asking the assistant.** When automatic mode is on and a message says something like "always use Black", "I prefer pytest" or "from now on, no new dependencies", the prompt hook saves that sentence itself, through the same policy and governance as the capture tool: secrets, contacts, IDs and health data are still refused, duplicates merge. Everything else in a message is still the assistant's call. Nothing is written for anyone with automatic mode off.

**Hooks on a Mac without the plugin runtime.** Both hooks now read the store on Apple's system Python too; before, they went silent there.

## What changed in 0.4.29

**Recall in every new session.** A new hook runs when a Claude Code or Codex session starts and hands the assistant your protected memories and preferences from the local store, at most a dozen short lines, so a fresh session applies them without being asked. On a prompt that reads like a task it adds one line asking the assistant to call memorysafe_find first. The hook reads the store only, injects nothing when the store is empty, and never blocks a session. Until now, recall depended on the assistant deciding to search, which a coding task rarely triggered.

## What changed in 0.4.28

**Coding-task recall.** Relevant formatting preferences and project styling rules can
now accompany directly matching memories. Direct matches keep priority and the
requested result limit is respected. This is a targeted vocabulary improvement,
not general semantic search.

## What changed in 0.4.27

**Move to the cloud.** The dashboard has a "Take your memory everywhere" panel: one button
exports your active memories to a file in your Downloads, ready to import at
memory.memorysafe.ca/account/import, with a link to create the free cloud account. Nothing
leaves this computer until you upload the file yourself.

**Listing.** The publisher is MemorySafe Labs, and the terms link points at TERMS.md.

## What changed in 0.4.26

**Open source.** The code is under the Apache License 2.0; LICENSE and NOTICE say so in
both places the hosts read them. The Terms of Use still govern the beta programme and ship
as TERMS.md beside the Privacy Policy.

**MemorySafe Cloud.** The README says how to use the same memory on every device:
sign in at https://memory.memorysafe.ca/ and add https://memory.memorysafe.ca/mcp to each app.

**Listing.** The plugin's listing name is MemorySafe, with documentation, support, privacy
and terms links in the manifest.

## What changed in 0.4.25

**Ready for Claude's plugin directory, second step.** On a computer with no Python, the
launcher now asks a small helper script to fetch one through uv, instead of running uv itself.
What it downloads, and where it keeps it, are unchanged.

## What changed in 0.4.24

**Move your memories with one command.** `memorysafe export` writes your active memories to a
file in your home folder, readable only by you; `memorysafe import <file>` adds them to another
MemorySafe store. Forgotten memories stay behind, dates and protection come along, and duplicates
merge instead of doubling. Delete the export file when you are done.

**Ready for Claude's plugin directory.** The plugin folder now carries its licence and its icon,
and the README says what the Claude Code prompt hook does.

**Memories saved in the same second list newest first.**

## What changed in 0.4.23

**A fix to 0.4.22's preference change, which could still lose a preference.** In 0.4.22, a
sentence with "now" or "instead" replaced a preference even when it was about something else:
"now prefers light mode in editors instead of dark mode" could replace "prefers green tea in the
morning" and leave dark mode in place. Now a preference only replaces another one about the same
thing ("dark mode in editors" and "light mode in editors"), or one it names ("coffee over tea").
A change that does not say what it replaces is shown to you to decide, and nothing is replaced.
If a preference went missing, ask your assistant to look in MemorySafe's history and restore it.

**British and American spellings are one memory.** "favourite colour" and "favorite color" no
longer make two copies of the same fact.

**A new version on the same named computer replaces the old note.** "Testbox-77 runs X 0.4.21"
followed by "Testbox-77 now runs X 0.4.22" no longer asks you to decide. A different program or a
different computer is still kept separately.

**The Terms and the Privacy Policy open from Setup.** Their links on the Setup page returned
"not found" on every plugin install, so 0.4.22 asked you to accept a policy you could not open.
The dashboard now also shows its version, and tells you when there is a policy to review.

Your memories and settings carry over unchanged.

## What changed in 0.4.22

**Your preferences no longer erase each other.** Every "prefers" sentence about the same person
replaced the one before it, so several different preferences (a drink, a seat, a screen mode)
left only the newest one in recall. The others were kept in history but disappeared from answers.
Now a preference only replaces another when it says it changed ("now", "instead", "switched to")
or is about the same thing ("dark mode" to "light mode"). If one of yours went missing, ask your
assistant to look in MemorySafe's history and restore it.

**Small wording differences no longer split a memory.** "e-mails" and "emails", or "follow-up"
and "followup", are recognised as the same memory instead of one replacing the other.

**Clear changes replace the old fact.** "Now prefers", "now lives in", "now works at" and a new
version installed on the same named computer replace the old fact instead of asking you to decide.

**The dashboard shows your newest memories, and looking at it no longer counts as using them.**
"Recent memories" used to show the most important memories, not the latest. Each dashboard load,
and each health check by an assistant, also counted as a search that used those memories, which
inflated "Memory searches", "Memories used" and "Most used". New views no longer count; counts
already recorded stay as they are.

**Privacy Policy 0.3.** It now says plainly that MemorySafe cannot tell whether a fact is about
another person, so automatic mode may store one if your assistant submits it. You will be asked
to read and accept it once. Nothing stops working in the meantime.

Your memories and settings carry over unchanged.

## What changed in 0.4.21

**You can forget any memory from the dashboard.** Decisions and preferences are protected by
default, and Forget, then Confirm, did nothing for them: the page refreshed with the memory still
there and no word of why. Your second click now counts as the confirmation for every memory,
protected or not, and if a memory cannot be forgotten the page says so. Assistants still ask you
before they forget a protected memory.

Your memories and settings carry over unchanged.

## What changed in 0.4.20

**The dashboard shows the version you installed.** Claude Desktop, Claude Code and Codex share
one dashboard but update at different times. When one of them was still a release behind, it
replaced the new dashboard with its own older one, so after an update the dashboard could show
the previous version, and switch back and forth depending on which assistant started last. Now
an assistant only ever replaces a dashboard that is older than itself. Once every assistant you
use is on 0.4.20, the dashboard stays on the newest release.

Your memories and settings carry over unchanged.

## What changed in 0.4.19

**You can decide a conflict from the dashboard.** The dashboard listed memories that "need a
decision" and gave you nothing to click; the only ways to answer were a chat with an assistant or
the command line. Each open item now has three buttons: **Keep both** (both are true, both stay
in recall), **Newer replaces older** (the older fact leaves recall but is kept and can be brought
back), and **Keep the older** (the newer update was wrong and is rejected). The first click only
asks; a second click on the same button decides. Open items are always listed first, and the
page refuses to decide a conflict that has already been decided, so a second browser tab cannot
flip an earlier decision.

Your memories and settings carry over unchanged.

## What changed in 0.4.18

**Three Windows fixes, found by a tester on 0.4.10.**

- **One dashboard, not two.** When two assistants started in the same second, Windows let both
  start a dashboard on port 8765, which duplicated the start-up snapshot and could run two
  assistant installers at once. A second dashboard can no longer take the port, and the
  launcher now makes sure only one is started.
- **An old 0.3.x start-up item no longer hides the new dashboard.** The old installer left a
  `MemorySafe Dashboard Service.cmd` in the Startup folder, which `uninstall` did not look for,
  and which started the old dashboard at every sign-in. `uninstall` now finds it, and the
  doctor names it when an older dashboard is holding the port, with how to remove it.
- **`memorysafe` and `memorysafe-mcp` work from an ordinary terminal and from other editors**
  when Claude Desktop is the packaged Windows app. They used to point into a folder only that
  app can see; they now use a copy in the MemorySafe data folder. They also no longer leave
  their settings behind in your terminal window.

Your memories and settings carry over unchanged.

## What changed in 0.4.17

**The dashboard is easier to read.** All its text is now 14 pixels or larger (a lot of it was 8
to 10), and the tokens-saved ring is bigger so its label fits.

**Every release page now says how to install.** The page a shared link opens lists what changed
and also the install steps, so nobody lands on a download with no instructions.

Your memories and settings carry over unchanged.

## What changed in 0.4.16

**A calmer dashboard.** The first view is about half as long. The savings comparison, the
most-used list and the governance trail fold under their headings, and the governance heading
still tells you how many items need a decision. Recent memories shows the latest three.

**Fewer false "one step left" rows on the setup page.** Claude Code now reads as connected when it
works through Claude Desktop, and says so. Codex gets its Connect button when the ChatGPT app is
installed, even before Codex has set anything up. The optional ChatGPT steps stay hidden until you
ask for them.

Your memories and settings carry over unchanged.

## What changed in 0.4.15

**Intel Macs install without compiling.** 0.4.14 updated a bundled security library to a version
that has no ready-made package for Intel Macs, so an Intel Mac had to build it from source on
first start, which needs Apple's developer tools and a network connection. Intel Macs now get the
newest version that does have a ready-made package; every other computer keeps the newer one.
Nothing else changes, and your memories and settings carry over unchanged.

## What changed in 0.4.14

**The setup page asks for less.** Claude Code is shown as covered when the Claude desktop app's
extension already reaches it, instead of asking you to install something you do not need. Each
assistant you do need to connect has one Connect button. Codex now gets that button when you
only have the Codex desktop app. The optional ChatGPT steps start hidden behind a link, and
finished steps fold away on your next visit.

**A security update to a bundled library.** The encryption library MemorySafe ships with was
updated to its current version to close five published security alerts. Nothing about your
memories or settings changes. The first start after updating rebuilds MemorySafe's private
runtime, so the setup page may show a short progress screen once.

Your memories and settings carry over unchanged.

## What changed in 0.4.13

**An unclear update no longer overwrites a clear fact.** When a new memory looks like it
might replace an older one but does not say so plainly, MemorySafe keeps both and marks
them for review instead of merging them or retiring the older one. It also keeps two
different systems or events apart when they only share words, and keeps amounts in
different currencies apart.

**Both sides of an open conflict stay in recall until you decide**, even when the optional
capacity limit is on. That limit is a soft target: protected memories and open conflicts
can keep the count above it.

Your memories and settings carry over unchanged.

## What changed in 0.4.12

**Nothing in how MemorySafe behaves.** Your memories, settings and commands are exactly as in
0.4.11, and the update does not rebuild the runtime.

**Every change is now checked on Windows, macOS and Linux before it merges**, including a real
first start on each, where before only a release was. This is the first version published
that way.

## What changed in 0.4.11

**Newer facts win, and you can see when they have not.** A later memory that changes a date,
time, amount or version on the same subject -- or says "moved to", "switched from X to Y" or
"now" -- replaces the older one instead of leaving both in recall. When a conflict is still
open, search marks both memories and shows how confident each one is, and the health score
drops until someone decides. An agent's lower-confidence guess no longer replaces a fact you
stated.

**Undo a wrong update in one step.** `resolve-conflict <id> revert` rejects the newer memory and
brings back the one it replaced. Restoring a forgotten memory reopens any conflict it was in.

**Protect what matters yourself.** A new tool and `memorysafe protect` / `unprotect` commands.
Forgetting a protected memory now asks for confirmation. `forget`, `restore`,
`review-conflicts` and `resolve-conflict` are commands as well as tools.

**Fewer false alarms and no lost text.** Routine notes that differ only in their numbers are no
longer merged into each other, auto-protected, or reported as conflicts. An optional capacity
limit, `MEMORYSAFE_MAX_ACTIVE`, is off unless you set it.

## What changed in 0.4.10

**Fixed: after an update, the dashboard could keep showing the old version.** On Windows the
page at <http://127.0.0.1:8765/dashboard> could go on being served by a previous install
indefinitely -- three versions behind, on the machine where this was found -- so what you saw
there was not what you had. MemorySafe now recognises its own dashboard properly and replaces
an old one when it starts.

**And the doctor says what to do about it.** If an old dashboard is still holding the address,
it now names the process and tells you to restart the assistant that started it, instead of
only reporting that the version is old.

## What changed in 0.4.9

**Fixed: MemorySafe's old registration in Codex could stop Codex loading any tools at all.**
Installs going back to 0.3.x wrote a `[mcp_servers.memorysafe]` block into
`~/.codex/config.toml` with Windows paths that TOML cannot read, so the whole file failed to
parse and Codex started with none of its servers -- not just without MemorySafe. Nothing new
writes that block, and `memorysafe migrate` removes an old one.

**If that entry keeps coming back, close Codex before removing it.** Codex writes
`config.toml` from what it has in memory, so an entry deleted while it is running reappears
the next time it saves. `memorysafe migrate` now says so before you run it.

## What changed in 0.4.8

**Fixed: `memorysafe doctor` could stop with an error instead of printing its report.**
On Windows, saving the output to a file or letting your assistant read it made the command
fail on the first tick it tried to print. `uninstall` had the same fault, and a memory with
an accent in it could stop `find` the same way. All of it prints properly now.

**Fixed: uninstalling could stop partway with "Access is denied".** Windows holds a file for
a moment after it is touched, so the uninstaller now waits and tries again. If something is
genuinely still in use it says so, and says what to do: close your assistants and run it
again, which picks up where it left off.

## What changed in 0.4.7

**You can take MemorySafe off this computer with one command.** `memorysafe uninstall` lists
everything it put here, with sizes, and changes nothing until you add `--apply`. Plugins leave
through each assistant's own installer, and the private runtime, the local state and any
hand-written registration go with them. **Your memories stay** unless you add `--purge`, which
copies the database to your home folder first and tells you where.

**Other MCP clients can share the same memory.** Cursor, VS Code, Windsurf and anything else
that speaks MCP can use `bin/memorysafe-mcp` in your MemorySafe folder as the command to run.
It is rewritten on every start, so it keeps working across updates. See **Other MCP clients**
above.

**The dashboard opens itself, once.** On the first start after an install it shows itself rather
than leaving you to type an address. Once only, never again, and `MEMORYSAFE_OPEN_DASHBOARD=0`
turns it off.

**The Claude Code row says what connecting it is for.** If you have the Claude Desktop extension,
sessions inside the desktop app already reach MemorySafe through it. The dashboard now says so,
and that connecting Claude Code is for using it in a terminal, where the extension cannot reach.

**The Beta Terms of Use and Privacy Policy now describe this product.** They were written for a
ChatGPT-only beta and said every request passed through OpenAI's systems, which was never true of
Claude Code, Claude Desktop or Codex: those reach MemorySafe on your own computer. The documents
now say where your memories actually go, and name Anthropic and OpenAI where content reaches
them. They are version 0.2, so the dashboard asks you to read and accept them again. Nothing
stops working while you do, and your memories are untouched.

**Fixed:** on Windows, an edit to the launcher could silently stop the `memorysafe` command from
being created, because `cmd.exe` cannot reliably find a label in a file with Unix line endings.
`migrate` also missed MemorySafe registrations inside individual projects, so a project could
still load it twice.
