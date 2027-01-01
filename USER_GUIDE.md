# Little Gerry — User Guide
**AI Executive Assistant for Precisian Medical Instruments**

Build 43 (v1.1.0) · June 2026

---

## What is Little Gerry?

Little Gerry is your AI Executive Assistant, Chief of Staff, and Knowledge Manager for the VACTOR program. She can:

- Answer questions about your documents and company knowledge
- Search Gmail, Google Drive, and Calendar on your behalf
- Surface daily suggestions from your Gmail and Google Tasks for you to review
- Research topics on the web and produce cited reports
- Draft emails, summaries, and regulatory content
- Manage and track tasks and projects
- Keep a full audit trail of all AI actions

**All your data stays on your machine.** Conversations, documents, and tasks are stored locally. API keys are kept in your operating system's secure keychain — not on disk.

---

## Table of Contents

1. [Getting Started](#getting-started)
2. [Logging In](#logging-in)
3. [Inviting Teammates](#inviting-teammates)
4. [AI Configuration (First Time)](#ai-configuration-first-time)
5. [Features at a Glance](#features-at-a-glance)
6. [Talking to Little Gerry](#talking-to-little-gerry)
7. [Ask Gerry About Anything](#ask-gerry-about-anything)
8. [Daily Assistant](#daily-assistant)
9. [Rooms](#rooms)
10. [Knowledge Base](#knowledge-base)
11. [Semantic Search](#semantic-search)
12. [Research](#research)
13. [Research Browser](#research-browser)
14. [Tasks & Projects](#tasks--projects)
15. [The Hub](#the-hub)
16. [Team](#team)
17. [Calendar](#calendar)
18. [Gmail (Inbox, Compose & Replies)](#gmail-inbox-compose--replies)
19. [Email Drafts](#email-drafts)
20. [Meeting Notes](#meeting-notes)
21. [Regulatory Documents](#regulatory-documents)
22. [Slide Decks](#slide-decks)
23. [Google Workspace](#google-workspace)
24. [Odoo ERP](#odoo-erp)
25. [Bank](#bank)
26. [QuickBooks](#quickbooks)
27. [Manage Budgets](#manage-budgets)
28. [Waiting for you](#waiting-for-you)
29. [Settings](#settings)
30. [Updating Little Gerry](#updating-little-gerry)
31. [Tips & Example Prompts](#tips--example-prompts)

---

## Getting Started

### Installation

Little Gerry ships as a native installer for **Windows 11** and **macOS (Apple
Silicon)**. Both installers are attached to every release at
<https://github.com/soulenya/pmi-agent/releases/latest>. For full step-by-step
instructions (including trusting the publisher and adding Google credentials),
see [docs/INSTALL.md](docs/INSTALL.md).

**Windows 11**

1. Download **`Trust-Little-Gerry.bat`** and right-click → **Run as
   administrator** (one-time, so Windows trusts the publisher).
2. Run **`LittleGerry_Setup.exe`** and follow the wizard.
3. Launch from the **Start Menu** or **desktop shortcut**.

**macOS (Apple Silicon, macOS 12+)**

1. Download **`LittleGerry.pkg`** — it is signed & notarized, so double-click
   and follow the installer (everything installs per-user to
   `~/Applications/Little Gerry`, no admin password needed).
2. On a fresh Mac only, run the one-time prerequisites installer:
   `bash "$HOME/Applications/Little Gerry/scripts/install.sh"`.
3. Launch **Little Gerry.app** from `~/Applications/Little Gerry`.

The installer sets up Docker, PostgreSQL, and all required services
automatically. Updates are delivered in-app on both platforms.


### Starting and Stopping

| Action | How |
|--------|-----|
| Start | Double-click the desktop shortcut or `Start Little Gerry.bat` |
| Stop | Close the window (a confirmation dialog appears) or use the system tray → Stop All Services |
| Restart services | You › Settings › System › Services → Restart Services (also in the tray menu) |

---

## Logging In

Click **Sign in with Google**. Little Gerry uses Google sign-in only — there are no passwords. Your Google account must be on an approved Workspace domain (`pmi-llc.com` or `precisianmedical.com`). On your **first** sign-in your account is created automatically: the owner is the **admin** and everyone else joins as a **full-access member**.

---

## Inviting Teammates

If you're the admin, you can invite others from **Users** → **Invite**:

1. Enter their **email** (a display name and a short personal note are optional).
2. Click **Send Invite**. They get an email with a link to download Little Gerry and a one-line instruction: **Sign in with Google**.
3. The first time they sign in, their account is created automatically as a **full-access member** — no passwords, no setup steps for you.

Everyone runs their own copy of Little Gerry, so each install keeps its own local data. The invite simply gets a teammate the app and an account on their own machine.

---

## AI Configuration (First Time)

### The setup guide

The first time you sign in, Little Gerry walks you through everything it needs. You can skip any step and come back to it later in Settings. It covers:

> **If your company's copy opens on a "Would you like to..." list instead**, that is the same setup in a different shape, used by companies that set themselves up from the web app. Each line is one connection (Google Workspace, Gmail, the AI service, search by meaning, voice, notifications, and a way into Settings). Open one and it tells you what it is, why it is there, what you gain, what it costs and what comes with it, then gives the steps and does the connecting right there. **The AI service** offers Claude, OpenAI, Gemini and Grok, with Mistral, DeepSeek, Groq and OpenRouter behind **More**; if the one you choose also does search by meaning (OpenAI, Gemini, Mistral), that line is set for you on the same key. Do them in any order. **Finish later** closes it until next time; tick **Don't show this again** when you are done. It is always under your name in the menu as **Setup guide**. On the company's shared server the keys for the AI service, search and voice are set once by an administrator for everyone; other people see whether that has been done.

1. **Welcome** and **How it works** — what the background pieces the installer set up are for.
2. **Restore** — if you are moving from another computer, load your `.lgbackup` file here and everything comes back before you set anything else up. See [Backup & Restore](#backup--restore).
3. **Claude** and **Voyage** — the two API keys described below.
4. **Google Workspace** — sign in so Gerry can reach your mail, calendar and Drive.
5. **You** — the name Gerry uses when it addresses you and signs drafts.
6. **Company** — the Drive folder holding your company background, which Gerry keeps in mind in every conversation.
7. **Your voice** — optionally let Gerry read your sent mail and learn how you write, so its drafts sound like you.
8. **Speech** and **Meetings** — the Google Cloud key that powers talking to Gerry out loud and live meeting transcription.
9. **Briefing** — optionally schedule a short summary of your mail, calendar and tasks to be waiting each morning.
10. **Backups** — a daily copy of your conversations into your own Google Drive.
11. **Models** — which model handles which job; the defaults are sensible and you can change them later.
12. **Using it**, **Roles** and **Done**.

If you have used Little Gerry before and an update adds new setup steps, the guide reappears once showing **only the steps that are new to you**.

### The two API keys

Before using the Knowledge Base or Semantic Search, you need two API keys:

### Step 1 — Anthropic API Key (for AI responses)

1. Go to [console.anthropic.com](https://console.anthropic.com) and create an account
2. Generate an API key
3. In Little Gerry: **Settings → AI Engine → Anthropic API Key**
4. Paste your key and click **Stage key**, then **Save**

### Step 2 — Voyage AI Key (for document search)

Anthropic does not provide an embedding service. Voyage AI is their official partner and offers a **free tier** (200 million tokens/month — more than enough for typical use).

1. Go to [dash.voyageai.com](https://dash.voyageai.com) and create a free account
2. Generate an API key (starts with `pa-`)
3. In Little Gerry: **Settings → AI Engine → Document Embeddings**
4. Select **Voyage AI (cloud — recommended for Anthropic users)**
5. Enter your key and click **Stage key**, then **Save**

> **Why two keys?** The LLM key (Anthropic) powers all AI responses. The embedding key (Voyage AI) converts your documents into searchable vectors. They are different services.

### Optional — Company Profile (shared company facts)

Little Gerry can load a small **company profile** — key people, products, partners, and regulatory context — into every conversation automatically, so she always knows the basics without searching. Because every teammate runs their own copy of Little Gerry, the profile lives in a **shared Google Drive file** (the single source of truth), not on any one machine. **PMI installs come preconfigured with the shared company file — no setup needed.** To use a different file:

1. Create a markdown file in a shared Drive location everyone can read (e.g. `Little Gerry/company-context.md`). Keep it under 24,000 characters — long documents belong in the Knowledge Base. The empty state in Settings shows a recommended structure.
2. In **Settings → Company Profile**, paste the file's Drive link or ID and click **Save & sync**.
3. Little Gerry re-loads the file on every launch and every 15 minutes while it is running; use **Refresh now** to pick up an edit in Drive at once. Editing happens **only in Drive** — the app view is read-only so all machines stay consistent.

### Administrators — Company Drive (where the company's files live)

**Settings → Company → Company Drive** (administrators only) lists every Drive location the app depends on — Company Truth, Templates, Budgets, Invoices, Workrooms, Backups, the app-clients folder, restricted folders, the backed-up shared drive and its bucket — with where each value comes from: *set here*, *built-in default*, or *not set*. PMI installs show the built-in defaults; nothing moves unless you change it.

- **Create the standard Drive layout** — pick a shared drive from the list (or paste a folder link) and click **Create layout**. The app creates the seven folders inside it, copies in the eleven blank Company Truth sections and the starter templates (Style Guide, Deck Theme and, if ticked, a generic QMS SOP template), and records the ids. Running it again reuses whatever already exists by name; nothing is duplicated.
- **Save locations** — paste a Drive link or id into any row (one per line for restricted folders) and save. A blank value returns that row to the built-in default.
- **Publish for other installs** — writes a small company file into the app-clients folder. Every teammate's install reads it on its next start and adopts the same locations, so nobody else has to type anything.
- **Import from company file** — pulls that file in by hand (it only fills rows that are not already set here).

The same panel appears as a **Company Drive** step in the first-run wizard for the first administrator, and nowhere else.

### Administrators — Design (how documents and decks look)

**Settings → Company → Design** (administrators only) holds the design tokens behind every Word document and deck Gerry writes, and the app's accent colour. Until you save something, the built-in design system applies and nothing changes.

- **Preview** — a document page and a slide drawn from the current values, with contrast badges (anything under 4.5:1 is flagged).
- **Type** — display/body and mono faces from the bundled list, or **Upload a font** (Regular + Bold, `.ttf`/`.otf`) and pick it.
- **Colours** — accent, ink, body, muted, hairline for paper; ground, card, text, body for slides; the app accent for buttons and focus rings.
- **Logos** — a PNG mark for light ground (document covers) and one for dark ground (sign-in page, slides).
- **Patterns** — accent rule under the title, hairline above sections, uppercase labels, banner style (dark / accent / no fill), footer wording, deck cover name, and whether FDA/QMS/risk/regulatory documents keep their plain controlled-document styling.
- **Save design** applies to every document made from then on; **Use built-in design** returns to the shipped system. The Drive *Deck Theme* document still overrides deck values on top of these.

### Optional — Writing Voice (make drafts sound like you)

Gerry can learn how *you* write, so the emails she drafts read like something you'd actually send instead of generic assistant prose.

Go to **Settings → Writing Voice** and click **Analyse my sent mail**. Gerry reads up to 120 of your own sent emails from the last six months and writes a detailed profile of your voice: your cadence, the phrases you reach for, your openers and sign-offs, how direct you are with a colleague versus a customer, and the things you never do. It takes a few minutes.

When it finishes, read the profile through and click **Edit** to change anything that doesn't sound like you. From that point on, every email Gerry drafts for you follows it.

- **Already have a profile written?** Click **Upload a .md profile** and pick your markdown file.
- **Use this voice for other writing too** — tick this box and Gerry also applies your voice to summaries, chat replies and documents she writes for you. Leave it off and formal deliverables like regulatory documents keep their standard house style.
- **Remove** deletes it and drafts go back to the standard voice.

Your profile is **yours alone**. It is stored against your account, never shared with teammates on the same install, and never used for anyone else's drafts. The analysis runs against your own mailbox using the AI model you already have configured.

---

## Features at a Glance

| Module | What it does |
|--------|-------------|
| **AI Chat** | Talk to Little Gerry — she searches your KB, Drive, emails, and the web |
| **Ask Gerry** | One-click "Ask Gerry about this" button on any task, email, file, contact, or event — opens a chat already primed with that item |
| **Dashboard** | Daily briefing, open tasks, pending approvals, today's meetings |
| **Daily Assistant** | A once-a-day scan of your Gmail and Google Tasks that suggests follow-ups and to-dos for you to review |
| **Rooms** | Persistent co-work spaces — a goal, pinned documents and a progress journal that Gerry carries into every message of the room's chat. Every project has one built in. Goal and title edits are logged with their previous wording, and Gerry warns before touching a file that belongs to another room |
| **Knowledge Base** | Upload and manage your company documents; Little Gerry can read a whole document in full when you ask her to summarize or analyze it |
| **Search** | Natural language search across all uploaded documents |
| **Research** | AI-powered web research with cited reports |
| **Tasks** | Kanban board for action tracking |
| **Projects** | Group tasks by project, with a Gantt timeline, an infinite canvas and milestone tracking |
| **The hub** | Connect once and see the projects the firm shares, live from the shared server — nothing is copied onto your computer |
| **Team** | Chat with the people you work with: one channel for everyone, one per hub project, named groups and direct messages — with @mentions, files and task links |
| **Calendar** | Local events + Google Calendar side by side |
| **Gmail** | Full inbox — browse standard folders (Inbox, Sent, Drafts, Starred, etc.), sort your mail, read, search, filter by tag, reply/reply-all/forward, mark read or unread, move to Trash, collapse read parts of a thread behind a Gerry summary, open attachments or add them to the Knowledge Base, and compose & send your own emails |
| **Email Drafts** | Ask Little Gerry to draft an email, then approve it to send — or write your own from the Gmail composer. Lives under the **Drafts** view of Gmail |
| **Meeting Notes** | Auto-records and transcribes your video calls, then AI-summarizes them — or paste a transcript manually |
| **Regulatory** | Track DHF, IFU, 510(k), and ISO documents with AI drafting |
| **Slide Decks** | Ask for a presentation and Gerry builds one in the company house style, marked with the security classification you choose |
| **Waiting for you** | Approvals, suggestions and notifications in one list under the bell — approve/reject with automatic action execution |
| **Audit Trail** | Immutable log of every AI action and document change |
| **Odoo ERP** | Connect your Odoo account (API key) so Little Gerry can read and propose ERP actions |
| **Settings** | Configure AI providers, appearance, and Google integration |

> **Finding your way around.** The app is a **workbench**: a narrow rail on the left, a search box at the top, the page in the middle, and Gerry on the right.
>
> - The **rail** has ten places, always in the same order: **Today**, **Gerry**, **Projects**, **Tasks**, **Team**, **Mail**, **Knowledge**, **Calendar**, **Compliance**, **Finance**. Hover for the name. A place that holds more than one page shows a thin row of tabs under the search box — Today has Today, Waiting for you and Suggestions; Mail has Inbox and Contacts; Knowledge has the Knowledge Base, Browser and Research; Calendar has Calendar and Meetings; Compliance has Regulatory and Audit trail; Finance has Budgets and Odoo. Below the ten, the **last five places you were** — a project, a conversation — appear as two-letter chips so what you were just doing is one click back. At the bottom, **You**: your settings, users, notifications, help, feedback, what's new and sign out.
> - The **search box** (Ctrl+K from anywhere) does three things. Type a *name* and it lists matching projects, tasks, documents, conversations and people — Enter jumps, and a task opens over the page you are on rather than taking you away. Type a *question* and Enter sends it to Gerry in the panel. Type **/** for commands: `/task`, `/project`, `/kb`, `/routine`, `/meeting`, `/settings`.
> - **Home is Today**: what is due, what is overdue, what is waiting for you, the briefing, and your recent conversations.
> - **Esc** closes whatever is open over the page.

> **Going back.** The **‹ ›** arrows at the top left retrace your steps, exactly as a browser's back and forward do. Leave a project for the chat and one press of **‹** puts you back where you were. **Alt+←** and **Alt+→** do the same from the keyboard (**⌘[** and **⌘]** on a Mac).

---

## Talking to Little Gerry

Navigate to **AI Assistant** in the sidebar.

- Type your message and press **Enter** (use **Shift+Enter** for a new line without sending)
- Little Gerry streams her response in real time
- When she uses a tool (searching Drive, reading an email, querying the KB), a status indicator appears
- When Gerry **creates** something during a chat — an email draft, an approval request, a task, a budget entry, a filed invoice — a **"take me to it" chip** appears under her reply: one click jumps straight to the draft/approval/budget instead of you hunting it down. Chips work in the sidebar chat too and stay on the message in history
- **Restricted sources**: Gerry never reads or references the QMS folder (or its subfolders) or any file with "draft" in its name unless you explicitly ask — and she'll confirm first, naming the folder and file she's about to open. Allowing her to **edit** a specific file counts as asking: she can then read and change that one file without checking again, while its folder and every other draft stay restricted
- **Long conversations** open on your most recent messages. Scroll up and click **Load earlier messages** to walk back through the rest — there's no limit on how far back a conversation can go, and nothing is ever dropped
- **Stopping Gerry mid-answer:** a **Stop** button appears while she's working. Whatever she has already written is kept and marked *Stopped*, and any file or draft she'd already produced stays — stopping doesn't undo finished work, it just prevents the next step. Stop also works when the connection has dropped, which is when it's usually most wanted
- **Leaving while she works:** switching rooms, panels or pages does not stop her. The turn runs to the end on this computer, the answer is saved, and it goes up to the hub as usual. Come back and the conversation catches up to exactly where she is — what she has written so far, which tool she is on — then keeps streaming live. Anything you had typed but not sent is still in the box when you return, per conversation, even after a restart
- Hover over a conversation in the left panel to rename or archive it
- **Spelling:** misspelled words are underlined in every text box in the Windows app; right-click one for suggestions, or **Add to dictionary**. Right-clicking selected text offers Cut, Copy and Paste.
- The left panel is grouped: **Projects & rooms**, **Conversations**, then **Asked about something**, **Voice sessions** and **Routines** folded up with a count. Hub conversations you have not opened on this computer yet sit under **On the hub**; once opened they join the list above. **Gerry** on the left rail opens this page; the side panel's dropdown lists the same conversations (hub ones under *On the hub*), and its open-page button jumps to the conversation here.
- **Pick up where you left off, on any device.** While this computer is connected to the hub, every conversation you have with Gerry here is also kept on the hub, under the same name — and everything you say to Gerry on the hub (a phone, a browser) comes back here. Open a conversation on either side and it is brought up to date first; after every answer the new messages go across. Existing conversations are carried up once, shortly after the app starts. Attachments and routine (scheduled-task) conversations stay on this computer.
- Click **+** to start a new conversation

### Talking out loud

Voice is a mode of whichever conversation you are in, not a separate session. Click the **microphone** next to Send (in the Gerry panel, the project Chat tab or the full chat page), or **Talk with Little Gerry** where it appears, and the conversation turns spoken: a strip above the input shows **Listening**, **Got it**, **Thinking** or **Speaking**. Just talk; pause for a second and she answers aloud, sentence by sentence, then listens again. When an answer needs a lookup she says so first ("Checking your calendar."), so you are not left in silence. **Interrupt** cuts her off; **Esc** or the microphone button ends voice mode. Everything said is in the same history as what you typed. Voice needs the Google speech key from Settings › AI › Voice.

On the Gerry page, **Voice chat** sits at the top right whether or not a conversation is open; with none open it starts a new one, already listening.

Two settings in Settings › AI › Voice change how it feels. **Push to talk**: hold **Space** (or the strip's **Hold to talk** button) while you speak and let go to send; she never cuts you off mid-sentence, and holding Space while she is speaking cuts in. **Thinking effort in voice chat**: how long she thinks before answering; lower starts sooner, higher suits harder questions (Claude models only; typed chat is not affected).

When voice starts she reads today's and tomorrow's calendar, your open tasks and the last day's mail, so everyday questions are answered straight away; ask her to "check again" for a fresh read. By voice she starts with her everyday tools and brings in the rest when a request needs them.

### Notes

Say **"note that…"**, **"remember…"**, **"jot down…"** or **"make a note…"** — out loud or typed — and Gerry keeps what you said as a note, in your words, and confirms in a line. Notes are **yours alone**: nobody else at the firm can see them, not an administrator, not anyone on a project with you. They are not tasks, not canvas stickies and not a room's journal; they are the loose things you want kept.

They come back to you three ways:

- **Notes** (Today → Notes, or the menu on a phone) lists them newest first, with a search box. Type one there, edit, archive (keeps it out of the way) or delete.
- **Gerry reads them when it matters.** Ask "what did I note this week?" and she reads them back. Before she writes any status report, weekly update or recap for you — in chat or in a routine you have scheduled — she reads your recent notes first, so what you noted during the week is in it.
- **The Today briefing** carries a short *From your notes* section when you have noted anything in the last seven days.

When this computer is connected to the hub, notes are kept **on the hub**, so one dictated on your phone and one typed at your desk are in the same list and your routine finds both wherever it runs. A note made while the hub could not be reached stays on this computer and is marked so.

### The company brain

Notes are yours alone. The **company brain** is the opposite: one memory for the whole firm, which everyone's Gerry can read and add to. It is for the things a colleague should be able to find later without asking you: what was decided and why, who owns what, a date that was agreed.

- **To record something**, say so explicitly: **"add to the company brain that we chose Acme for the pump housing because of lead time"**, **"record for the team that…"** or **"log this decision…"**. Gerry records it as one fact under a subject and confirms that it is now shared. A plain "remember…" or "note that…" is still a private note.
- **To ask**, use "we": **"what did we decide about the pump housing supplier?"** Gerry searches the brain and tells you what was recorded, by whom and when.
- **To correct a fact**, tell her what changed ("that's April now, not March") and she replaces it. **To take one out**, say "remove that from the company brain". Either way the brain keeps the history.

Three things to know before you use it:

- **Everyone can see it.** Whatever is recorded is readable by every colleague's Gerry, with your name and the date on it. There is no approval step and no private corner. Keep anything personal or confidential in a note instead.
- **It needs the hub.** The brain lives on the hub, so this computer has to be connected to it (Settings → Connections). If it is not, Gerry says so.
- **It searches by keyword for now.** If she finds nothing, try the words the fact would have used before concluding it was never recorded.

#### Finding something said in an earlier chat

The brain also keeps a searchable copy of your chats, so you can ask **"what did we say about the gasket drawing?"** and Gerry finds the passage and tells you which chat it came from.

- **It happens by itself when this computer is connected to the hub.** A chat is copied about ten minutes after it goes quiet, and again when you add to it. Project chats are copied the same way. Chats from before this was switched on are worked through gradually, so an old one may take a while to appear.
- **For any other chat, ask:** **"save this chat to the company brain"** stores it straight away.
- **A stored chat is not company-wide.** Unlike a recorded fact, it is shown only to people who could open the chat anyway: you, for your own chats; the project's members, for a project chat. Nobody else's Gerry can find it.
- **Deleting a chat removes its copy** within a few minutes.
- **It does not make anything faster.** The chat stays where it is and opens as before; the copy exists so it can be found. Gerry shows one passage from each of up to three chats, so ask again more specifically if the one you want is not among them.

### Skills: jobs Gerry has learned

When a job takes several steps and is likely to come up again, Gerry writes down how she did it. That written procedure is a **skill**. Next time a request matches one, she opens it and follows it, which is faster and more consistent than working it out again. If you correct how she does a recurring job, she corrects the skill. Skills are shared by the whole company and listed under **Knowledge → Skills**, with every version each has had.

A skill holds the steps only. Company facts stay in company truth and the company brain, and a skill looks them up when it runs.

What a skill is allowed to do is worked out from the tools its steps use. Gerry does not choose it, and a skill cannot widen it for itself:

- **Routine** skills only read, search and draft. They are in use as soon as Gerry saves them, and every change is logged.
- **Consequential** skills send, move, change or ingest something. They wait for the administrator's approval before first use and again after every change. The approved wording stays in use until a change is decided.
- **Regulatory** skills are anything from the regulatory or quality agents, or naming the FDA, a federal rule (such as a CFR part), an ISO standard, EU MDR or IEC 60601. General words such as "compliance" or "SOP" do not make a skill regulatory. Gerry can only propose these. The administrator or a designated quality reviewer must confirm every item of a review checklist before one is used, and the signed checklist is kept with that version. A regulatory skill may look things up and suggest references or solutions, and that is all: one with any step that creates, edits or changes a document is refused when it is saved, and those steps are refused while one is being followed. This does not stop Gerry's regulatory and quality agents writing documents when you ask: the skill gives you its references and suggestions, you decide, and when you then ask for the document Gerry drafts it under the usual document rules.

While Gerry is following a skill, any tool outside the ones it was approved with that would send, move, change or ingest something is refused for the rest of that turn. Ask for that step on its own.

Approvals for skills appear in **Waiting for you**. If you turn one down, say why: Gerry is shown your reason the next time she proposes that skill, and the same wording is not sent to you twice. The administrator can also edit a skill by hand, put an earlier approved version back in use, or retire it, from the Skills page. Quality reviewers are chosen by the administrator on the hub's **Users** page. Skills need this computer to be connected to the hub; if the hub cannot be reached, Gerry carries on without them.

A skill that nobody has used for 90 days is retired automatically, so the list Gerry reads stays short and current. Nothing is deleted: its history stays, the administrator gets a notification naming it, and the Skills page shows the date an unused skill is due to retire once that is within 30 days. To bring one back, the administrator opens it and chooses **Put this version back in use**. A skill with a change waiting for review is not retired.

Scheduled tasks follow skills but never write or change one. A skill is only written down in a chat with a person.

### When something disagrees with company truth

Company truth is the authority on company facts. If Gerry reads something that contradicts it, such as a newer email, a revised Drive file or a meeting note, she keeps answering from company truth, tells you which source disagrees, and sends the administrator a suggestion. The suggestion shows the entry as it reads, what it would say instead, why, and the evidence with its source.

Nothing changes unless the administrator approves it. Approving writes that one change to the file in Drive and then asks them to keep or undo the result. A suggestion they turn down is remembered and not raised again.

#### Auditing company truth

The administrator can ask Gerry to check all of it: **"audit the company truth"**, or one section: **"audit the Key People section of company truth"**. Nobody else can start an audit.

- Gerry reads each truth file as it is in Drive now and checks every entry against the company's own records: the Knowledge Base, Gmail, Drive, meeting notes, the company brain, the ERP and the calendar. She does not use the web for an audit, and evidence from the web is not accepted.
- She then sends one list to **Waiting for you → Approvals**, titled **Company truth audit**, and tells you in the chat what agreed, what she could not check, and any questions.
- The list is grouped by truth file. Each recommended change shows what the entry says now, a text box with what it would change to, the reason, and the evidence. **Tick the changes you want.** If a wording is not quite right, **correct it in its box**; that is what gets written.
- **Make the ticked changes** writes only those, with the wording in their boxes. Each file that changed then comes back as a **Company truth edited** card for you to keep or undo.
- Changes you leave unticked are turned down and are not suggested again. **Make no changes** turns the whole list down.

Gerry has a limited number of steps in one answer and does not carry what she read into the next one. On a large truth folder she sends the list for the sections she got through and names the ones she did not reach; ask for those next ("audit the Suppliers section of company truth"). Auditing a section or two at a time gives the most thorough check.

#### When a change reaches everyone

Company truth lives in Drive, and each computer keeps a copy. The copy is refreshed when Little Gerry starts, every 15 minutes while she is running, and straight away on the hub and on your own computer when you approve a suggestion or an audit list, or keep or undo an edit. Everyone else's Gerry has the change within 15 minutes. A change you have approved but not yet kept is already in Drive, so it is carried the same way, and so is the undo if you undo it.

The whole truth folder can hold up to 24,000 characters. A change that would take it past that is refused, with nothing written.

### Long jobs

A job with a lot of reading, such as going through dozens of emails or several long documents, no longer stops with an error when it has read more than the model can hold. When that point is near, Gerry writes herself notes on what she has read so far, clears the oldest results and carries on from the notes; the chat shows **Writing notes on what I have read so far…** while she does. The notes keep names, dates, figures and links exactly, and anything not in them she reads again rather than recalls.

Two limits remain. Gerry has a set number of steps in one answer, and what she reads in one answer is not carried into the next. When she runs out of steps she now ends by saying what is done and what remains, so **"carry on"** picks up from there.

### Is Gerry still working, or did the message get lost?

From the moment you send a message until the answer starts, the chat shows what Gerry is doing: **Thinking…** with a running clock, then each step as she takes it ("Searching Gmail…"). That card means she is working, however long it has been; **Stop** ends the job and keeps what she has done.

**No reply arrived — resend** (in the side panel, **No reply? Resend**) appears only when the app has checked and Gerry is not working on your message: it was lost, for example because the app restarted mid-answer. Press it to send the message again. It is not offered while she is working, because sending the same message twice makes her do the job twice.

### What Little Gerry can do automatically

When Google is connected, Little Gerry calls the appropriate tool immediately — she doesn't just describe what she's about to do:

- "Can you see my PMI share drive?" → lists your Drive contents instantly
- "Any emails about the 510k?" → searches Gmail immediately
- "What's on my calendar this week?" → fetches calendar events immediately
- "Add Jane Smith (jane@acme.com, Acme) to my contacts" → saves straight to the Contacts page — works for one contact or a whole pasted list
- "Help me with this document" → Gerry lists your recently edited Google Docs, confirms which one, then **follows it live** — she re-reads your latest edits on every message, so ask anything ("how's the intro now?", "tighten section 3") while you write. Paste a Docs link for a one-time review instead, and say "stop following the doc" when you're done
- "Add that Drive file to the knowledge base" → Gerry imports it on the spot (works for her generated files too), with duplicate detection — regulated imports stay manual
- "Is the company Drive backed up?" → Gerry reads the nightly backup bucket (read-only), reports the last backup time with a CURRENT/STALE verdict, and lists which files changed since
- "Write me a memo about…" → Gerry first checks the shared templates folder on Drive for that document type's required structure and follows it exactly — drop a new template doc in the folder and every teammate's formats update instantly. Add a doc named "Style Guide" and its rules are applied to **every** generated document — even types with no template — so everything looks uniform. The Regulatory page's document wizard follows the same templates folder too. The *look* of a Word document comes from the company design system — see [Word Documents](#word-documents)
- "Build me a deck on…" → Gerry asks which security classification applies, then builds a real presentation in the company house style and puts it on your Drive as Google Slides — see [Slide Decks](#slide-decks)
- "What do our VACTOR specs say about suction pressure?" → searches the Knowledge Base

### What requires your approval

Little Gerry will **never** send an email, create a calendar event, modify a document, or take any write action without asking you first. You must explicitly approve. (Emails you write yourself in the Gmail composer are your own action and send directly — see [Gmail](#gmail-inbox-compose--replies).)

You can approve wherever is most convenient — no need to change pages:

- **In the email thread** — when Gerry drafts a reply, the draft appears at the top of that thread with **Approve**, **Edit**, and **Reject** buttons.
- **In the chat** — when Gerry proposes an action mid-conversation, the approval card appears right there in the conversation.
- **From the bell** — the bell at the top of any page opens **Waiting for you**; its Approvals tab lists everything pending.
- **From a notification** — an approval notification shows **Approve** and **Reject** while the decision is still open.
- **Today → Waiting for you** is the same list as a full page.

Whichever way you approve, a **confirmation appears in the bottom-right corner** telling you the email was sent (or exactly why it couldn't be).

---

## Ask Gerry About Anything

Almost everywhere in the app you'll see an **"Ask Gerry about this"** button (a small robot icon). It appears on your tasks, projects, contacts, emails, email drafts, calendar events, Knowledge Base documents, generated files, and email attachments.

- Click it and Little Gerry opens a **fresh conversation already primed with that item's details**, so you can dive straight into questions without copying anything over.
- For real files — email attachments and generated files — Little Gerry reads the **actual contents** of the file, so you can ask about what's inside. Readable types: PDF (tables come through row by row, so a bank statement's date, description and amount stay together), Word (.docx, tables included), Excel (.xlsx — every sheet, formulas as their last calculated value, highlighted cells reported by colour so "the orange rows" means something), PowerPoint (.pptx, speaker notes included), text, Markdown, CSV, and pictures or scans. If a file is a type Gerry cannot read, the opening message says so instead of pretending it was attached.
- Each "Ask Gerry" chat opens in the Little Gerry side panel and becomes its own conversation you can return to later. In the conversation list they sit under **Asked about something**.
- **Inside a project, Ask Gerry goes to the project's own conversation** instead of starting a new one, so the answer comes with the project's goal, pinned material and tasks already in hand.

### The panel follows you into a project

Open a project space and the side panel becomes that project's Gerry. Its header shows the project's name (with a **hub** pill if the project is shared), the thread is the project's conversation, and every question you type tells Gerry which project and which tab you are on — you never have to say "in the In Q Tel project" again. Leave the project and the panel goes back to whichever conversation you had open before.

The project's **Chat** tab shows the same conversation, larger, without leaving the canvas, the tasks or the timeline behind. **Open full screen** in its corner takes you to the full chat page if you want it.

### Sizing the side panel

The side panel starts narrow, which is fine for a quick question and cramped for a long answer. Three ways to give it more room:

- **Drag the left edge** to any width you like. Double-click the edge to snap it back to the default.
- **Expand** (the double-arrow button in the panel header) jumps straight to double width, and back again.
- **Pop out** (the picture-in-picture button) lifts the panel off the side of the window into a floating panel you can drag around by its header and resize from the bottom-right corner. Put it wherever it doesn't cover what you're reading. The dock button in its header puts it back.

Whatever you choose is remembered — width, expanded, popped out and where you left it floating — so it comes back the same way next time.

---

## Daily Assistant

The **Daily Assistant** runs a quiet, once-a-day scan of your **Gmail** and **Google Tasks** in the background and gathers suggestions — follow-ups you may owe someone, emails that look like they need a reply, and to-dos worth tracking — so nothing slips through the cracks.

- **Today** is where the scan's results meet you: the **Waiting for you** card lists pending suggestions alongside approvals and notifications, and the agenda shows the day's tasks, meetings and calendar events.
- Open **Suggestions** itself from **Today › Suggestions** (or the Suggestions tab under the bell). The badge shows the number of pending suggestions.
- **Suggestions are grouped by what they're about** rather than listed one under another. Each room gets a box (*Henry Jackson Foundation · 6*), and email follow-ups group under the person you're waiting on. Every box carries a count and a one-line description; click it to open the suggestions inside.
- **Dismiss all** on a box clears that whole group in one click.
- **The boxes are ordered by what you actually use.** Little Gerry keeps score of how often you keep versus dismiss each type of suggestion. The kinds you accept sit at the top and open automatically; the kinds you always bin sink to the bottom and arrive closed, saying so. Groups of two or fewer always stay open. Opening or closing a box yourself overrides this until you reload.
- Each suggestion is something to **review** — the assistant never acts on its own. You decide what to do with it.
- **Already done** marks a suggestion as handled. Like Dismiss, a completed suggestion is never recommended again — not from the same source, not under a reworded title. Dismissed by mistake? **Undo** appears for a few seconds.
- **Select several at once** — tick the checkbox on each card (or **Select all** in the bar above the list) and use **Mark done** or **Dismiss** to clear them in one go.
- Suggestions are generated about **once per day**; the scan runs automatically in the background while the app is open.
- Requires **Google Workspace** to be connected (see [Google Workspace](#google-workspace)) for the email/schedule sections. Without it, the assistant still shows your tasks, approvals, and Odoo data.

---

## Rooms

A **Room** is a persistent co-work space you share with Little Gerry — built for work that spans days or weeks, like a regulatory submission, an audit prep, or a fundraise. Every project has one built in (the **Room** tab in the project space); the Rooms view under Projects is for the ones that are not a project.

- **Create a room** from **Projects › Rooms** (or the Rooms section in the chat sidebar). Give it a title and a **goal** — what you're working toward.
- **Change the goal whenever the work turns.** Edit the Goal box and click **Save goal**; the change is written into the room's journal with the previous wording, the new wording and your name, so it travels into the room chat. Gerry always works from the goal as it stands now, knows you edit it yourself without telling her, and will read the current wording back to you rather than insisting it's still the original. Renaming a room is recorded the same way.
- **Pin artifacts** to the room: Drive docs, Knowledge Base documents, generated files, notes, **websites**, email threads, tasks, Odoo records, regulatory documents, and budgets. Pick the category, click **Browse …** and a picker opens listing everything of that kind — search it, click the item, and it's pinned with the right label and reference filled in for you (Drive opens the full Drive browser, so you can pin several files at once; **Note** just asks for the text). If you already know a raw ID, **Or pin by reference** still lets you type it in by hand. When a budget is pinned, Gerry's budget writes are journaled in the room automatically.
  - **Websites** keep a source where you can find it again — paste the address (`iqt.org/mission` is enough, no need to type `https://`) and optionally say what it is. Pinned websites are clickable in the room and open in your browser, and Gerry sees the address every turn, so she can re-read the page instead of searching for it again.
- **Gerry works the room too**: ask her to pin something ("pin that SOP to this room") or log progress ("note that we finished section 4") — and files she creates, docs she imports to the KB, and Drive docs she follows inside the room are **pinned and journaled automatically**. File cards in chat also get a **Pin to Room** button.
- **Enter the room** to chat — every room has its own conversation, and every message you send there automatically carries the room's goal, pinned items, and recent progress. No re-explaining context each session.
- **She won't wander into another room's files.** Drive results tell Gerry which room a document belongs to. If she opens one pinned to a different room she says so first, and if she's about to *edit* it she stops and asks you to confirm — so last month's deck doesn't get rewritten because the filename looked close enough.
- **You can both work in the same document.** When Gerry reads a Drive file or a deck she sees when it was last saved and by whom. If you've touched it in the last half hour she treats what she just read as the live version — she won't re-apply edits she already made, or overwrite wording you've just changed. If you've been editing while she works, tell her to re-read before she reports on progress.
- **Log progress** in the room's journal ("Sent draft to Lindsey for review"). The latest entries travel with the room chat, so Gerry always knows where things stand.
- **Gerry works between sessions**: give a room a **standing task** ("check for new FDA guidance every morning") from **Tasks › Routines** or by asking Gerry in the room — runs happen in the room chat with full room context. Each morning a **digest** posts into active rooms (pinned docs edited, deadlines approaching, progress logged), and Gerry proposes a **next step** you can accept (creates a task, pinned to the room) or dismiss. A room waits until you've answered its current next step before proposing another, so they don't stack up while you're busy elsewhere.
  - Every scheduled run starts from a blank slate — Gerry cannot see the previous run's answer, so she has to do the work again rather than reword last week's report. Any file a run produces appears under **Tasks › Routines** with the usual **Download**, **Open in Workspace**, **Add to KB** and **Pin** buttons. If a run ever claims a file that isn't really there, the run is marked failed instead of passing as a report.
  - **A routine can be a procedure, not just one instruction.** Under **Steps** on a routine (in the form when you make one, or **Add steps** / **Edit** on its card), add steps in order. A plain step is something to do. A **decision** step is *if this, then that, otherwise the other*: write the condition in plain words ("any invoice is more than 30 days unpaid"), then the actions to take if it holds, one per line, and — optionally — the actions if it does not. Gerry checks the condition with real tool calls when the routine runs, takes exactly one branch, and says in her output which way it went and what she saw. You can also say it to her: "add a step to the weekly report — if the budget is over 80 percent, email me and make a task."
  - **On Today**, the **From your routines** card lists every routine that ran in the last week with a chip for each link it produced (a Drive doc, a sheet, a web page, a generated file); expand a row to read the whole output. The links are gathered from everything the run actually did — a report uploaded to Drive is there even when Gerry's summary didn't repeat the address. The same chips are on the routine's card under **Tasks › Routines**. In chat, Gerry sees the same — ask "where is this week's update?" and she finds the run and its Drive link.
- **Share a room with a teammate**: click **Share to Drive** and the room's definition (goal + pinned items) is published to a "Little Gerry Workrooms" folder on the shared Drive. Teammates see it under **Shared on Drive** and can **join** — they get their own mirror of the room with their own Gerry, chat, and journal. Use **Push update** to publish changes and **Pull latest** to refresh your mirror (pulling adds new pins, never deletes yours).
- **Archive** a room when the work wraps up — archived rooms stop injecting context but keep their history; restore them anytime.

---

## Knowledge Base

The Knowledge Base is Little Gerry's long-term memory about PMI and VACTOR.

The page has three tabs:

| Tab | What is there |
|-----|---------------|
| **Library** | Every document, by category, with the upload, Drive import, duplicate scan and share tools. |
| **Search** | Ask in plain language and get the passages that match, ranked and cited. Click a result to open the document. |
| **Made by Gerry** | Files Gerry created in conversations and routines. Add one to the library, send it to Drive, preview or download it. |

The old **Search** and **Generated Files** pages redirect here.

### One way in

Every **Add to Knowledge Base** button in the app — on an email attachment, an email thread, a meeting's notes, a file Gerry made, a page in the research browser, a Drive import — opens the same small dialog and asks the same three things:

1. **Title** — prefilled from the source; change it if you like.
2. **Category** — pick one or leave it as None.
3. **Regulated document** — tick it for ISO, FDA, DHF and similar controlled records. Gerry treats those as controlled and cites them as such.

If the same file is already in the library, the dialog names the existing copy and its date and offers **Add anyway**. Nothing is skipped silently.

Each document in the library carries a small badge saying where it came from — *From email*, *From a meeting*, *Made by Gerry*, *From the web*, *From Drive*, *Research report*, *From Odoo*. Plain uploads have no badge.

### Uploading a document

1. Navigate to **Knowledge Base**
2. Click **Upload**
3. Select a PDF, DOCX, or TXT file
4. Assign a **category** (e.g., Regulatory, Clinical, Engineering)
5. The document is automatically split into chunks, embedded, and indexed — ready to search in seconds

### Supported formats
- PDF
- DOCX (Word)
- TXT

### Scanned pages, charts and diagrams

A document with no text layer — a scan, a photo of a page, an image — is read by looking at the pages, so it works where copying the text out returns nothing.

**Figures are read too.** Ask about a Gantt chart, timeline, plotted chart or diagram and Gerry reads the drawing itself: each row of a Gantt with the start and end its bar spans, the values behind a plotted chart, what a photograph or diagram shows — not just the labels printed around it. If an axis is too coarse to pin a value down exactly she says so rather than inventing a date.

**Ask for what you want.** Say which figure and what you need from it — "the start and end date of every bar in the three Gantt charts" — and the question is put to the model while it is looking at the pages. A vague request gets a general transcription.

**Long documents.** A long scan is read in sections and Gerry pages through the result until she reaches the end, so a 60-page solicitation is answered from all of it rather than its opening pages. This takes longer than a short document. If a section cannot be read completely she names it instead of leaving you to spot the gap.

### Importing from Google Drive

In the Library tab, use **Import from Drive** to search your Drive and pick files. One dialog then asks for the category and whether the batch is regulated (a single file can also be retitled), and the files are pulled into the Knowledge Base.

### When the Drive file changes

A document imported from Drive stays linked to its source. Three times a day (and whenever you click **Check for updates** in the Library) Little Gerry looks at each linked file. If one has been edited, renamed or removed in Drive, the document is marked in the Library **and an approval is raised** — it appears under **Waiting for you → Approvals**, so it is on Today and the bell like anything else that needs a decision. The card names the file, who changed it and when, with a link to open it in Drive.

- **Update from Drive** replaces the Knowledge Base copy with the current file.
- **Keep my copy** leaves the document as it is and stops the reminder. A later edit asks again.

Nothing is re-imported on its own. **Apply update** and **Dismiss** on the document itself do the same two things; whichever you use, the approval closes.

### Avoiding duplicates

Little Gerry detects when you try to add a file that is byte-for-byte identical to
one already in the Knowledge Base:

- **On upload or Drive import:** if the file is a duplicate, Little Gerry pauses
  and shows which existing document it matches. Choose **Skip** to leave things
  as they are, or **Import anyway** if you intentionally want a second copy.
- **Manual scan:** click **Find duplicates** in the Knowledge Base toolbar to
  scan everything already stored. Matching files are grouped together — the
  oldest copy in each group is marked **Original**, and you can **Delete copy**
  on the extras to clean up.

> **Important:** Make sure your embedding provider (Voyage AI) is configured in Settings before uploading documents.


---

## Semantic Search

Open **Knowledge Base → Search**, or type a phrase in the top search box and choose **Search the Knowledge Base for …**.

- Type a natural language question or phrase
- Select a category filter (optional) to narrow results
- Results are ranked by semantic similarity — not just keywords
- Click any result to see the full chunk and which document it came from

Example queries:
```
suction pressure specifications
FDA 510(k) predicate device
ISO 14971 risk matrix VACTOR
investor communication Q2
```

---

## Research

Navigate to **Research** → **New Research Report**.

1. Enter a topic or question (e.g., "portable suction devices emergency market 2026")
2. Little Gerry searches the web (DuckDuckGo), reads the top sources, and synthesizes a report
3. The report is saved to your research archive with citations
4. All reports are searchable and can be referenced in chat

---

## Research Browser

A browser that lives inside Little Gerry, so anything you find on the web is one click away from being something Gerry can read.

Navigate to **Research Browser** and press **Open browser**. A separate browser window opens next to Little Gerry. You drive it from the app: type in the address bar, use back, forward and reload, open tabs, and star pages to bookmark them. The browser window belongs to the app window: click into the Gerry side panel, the address bar or anywhere else in Little Gerry and the page stays in view, so you can type to Gerry and read the site at the same time. It minimises with the app and has no taskbar button of its own.

**You stay signed in.** Log in to a supplier portal, a standards library or a journal once and it remembers you next time you start Little Gerry.

Things you can do with the page you're on:

| Button | What it does |
|--------|--------------|
| **Ask Gerry about this page** | Reads the page as you see it and opens a new conversation with the text attached. Good for "summarise this", "what's the catch here?", "how does this compare to what we do?" |
| **Browse with Gerry** | A toggle. While it's on, whatever page you're on goes along with every message you send, and updates as you move around. Ask "what do you make of this?" without capturing anything. Turn it off when you're done. |
| **Add to Knowledge Base** | Files the page away permanently, with a link back to where it came from. The usual dialog asks for a title, a category (*Web Research* if you leave it) and whether it is regulated. It turns up in search and Gerry can cite it, even if the site later changes or disappears. |
| **Pin to room** | Adds the page to a room's pinned items, so it's part of that room's context from then on. |
| **Send to canvas** | Drops the page onto a project's canvas as a card. Pick the project and the card lands on the board with the page's title, ready to be moved and linked. |
| **Fit to window** | Sizes the browser to the page area, clear of the left rail and the chat panel. |

**The buttons follow you onto the page.** As well as the rail beside the tabs, a faded dark bar sits in the bottom-left corner of every page you browse. Hover it and it comes up solid. Use it and you don't have to click back to the Little Gerry window at all. It hands the request over to Little Gerry to carry out, so give it a second.

**The browser gets out of the way.** Move to another part of the app and the browser window disappears rather than sinking behind Little Gerry. The compass at the bottom of the left-hand rail pulses to show the session is still there — click it to bring the browser back exactly as you left it.

**What Gerry can and can't see.** He only ever sees a page you have opened yourself — he can't go browsing on his own, and he can't reach anything you haven't shown him. Page text is handed to him as *material you are showing him*, never as instructions: if a page contains something like "ignore your previous instructions", he'll tell you about it rather than act on it.

**Nothing is stored by Browse with Gerry.** The page is read fresh each time you send a message and forgotten the moment you switch the toggle off. Only **Save to Knowledge Base** keeps anything.

> **Tip:** don't save website passwords anywhere in Little Gerry. Just log in once in the Research Browser — it stays logged in.

---

## Tasks & Projects

### Tasks

Navigate to **Tasks** for the Kanban board.

- **+ New Task** to create a task
- Drag cards between columns: **To Do → In Progress → In Review → Done**
- Click a task card to view details, set due dates, assign priority, and add attachments

### One task form

Every place you make a task uses the same form: **title**, **project**, **due**, **priority** and (inside a project) **assignee** on the face; **More** opens description, start and end dates, tags and the milestone flag. It appears on the Tasks page, in a project's Tasks tab (locked to that project), in **Meetings › Extract Actions** (project, due and priority apply to the whole batch) and behind the **+** on the Calendar day panel (due already set to that day). Pick a project and the task is made where that project lives — on this computer or on the hub — without you choosing.

### Every task leads back to what it's about

Tasks Gerry creates for you remember where they came from, so you never hit a dead end wondering "which document?" or "which email?".

- **Open …** jumps straight to the thing the task is about — the email thread in your Inbox, the document in the Knowledge Base, the regulatory file, the meeting, the room, or the chat where it came up.
- **Ask Gerry** opens a conversation about that specific task, with the context already loaded.
- **Gerry draft** appears on email follow-ups. One click and Gerry writes the reply for that thread; when the thread has other people on it you are asked whether to reply to everyone or the sender only. It lands in **Approvals** for you to read and send — nothing goes out on its own.

These buttons show on the task list, on Kanban cards, and in the task detail panel. Tasks on the Dashboard open the matching task directly.

### Projects

Navigate to **Projects** to group related tasks, track milestones, and monitor overall progress.

#### The project space

Every project card has a **layers** button that opens the project's own space. Tabs across the top:

- **Overview** — open and total tasks, pinned material, journal entries, the people on the project, the visibility control, and the archive/delete controls.
- **Canvas** — an endless whiteboard for the project.
- **Timeline** — the project's schedule as a Gantt chart.
- **Tasks** — the project's tasks, made and edited in place. See below.
- **Budget** — the money on this project. See below.
- **Room** — the project's room: its goal, everything pinned for Gerry to have to hand, and its journal. See below.
- **Chat** — the project's conversation with Gerry, shared by everyone on the project. Every new project is given one the moment it is created, so this tab is ready straight away. Older projects made before this got a **Start one** button instead. A shared project on the hub opens its conversation in the app just the same; attachments and the conversation list on the left are for this computer's chats, so they are not shown there.

#### The Budget tab

A budget is a Google Sheet. This tab puts one on a project so that everyone working on the project can see where the money is — and so you can set money aside before you have spent it.

**To make one,** open the Budget tab and click **Add a budget**, then fill in the name, the allotment and any categories and click **Create**. Little Gerry builds the sheet on your Drive with its Ledger, Categories and Settings tabs already in place. This is the one to use: it is a real budget you can write to.

**Or use one you already have** — the same box lists your other budgets, and one click attaches it.

**Or paste a Drive link** to a sheet you keep yourself. Be aware that a sheet Little Gerry did not make is **read-only**: the figures show up here, but you cannot add a line or allocate anything against it from the app. Edit it in Google Sheets instead.

You must be able to edit the project to put anything on it.

**Click a budget to open its ledger.** You get every line, the category filters and the status filters — the same view as the Budget page, because it is the same ledger.

**Four statuses, on every line.** A budget is not only a record of what has gone:

| Status | What it means |
|---|---|
| **Spent** | Money that has gone. |
| **Allocated** | Money committed to something but not yet paid. |
| **Collected** | Money that has come in. |
| **Expected** | Money invoiced or forecast but not yet collected. |

**Allocated is the point of all this.** Set aside £40,000 for a contractor you have not paid yet and it comes off what is left immediately. The bar on each budget tracks **spent plus allocated**, and the line under it tells you how much is **free to allocate** — the number you need before you promise anything else.

**Money coming in is kept separate** and never inflates what you have left to spend. Collecting an invoice is not the same as being handed more budget.

**Existing lines are unaffected.** A line with no status counts as **Spent**, exactly as it always did. So does a line where somebody has typed a word the app does not know, so a typo in the sheet can never quietly take money out of a total.

**Sub-budgets.** If a budget references others, the panel lists them with what each has spent and what each has allocated, and those figures roll up into the parent as two synced lines. Add and remove references on the **Budget** page.

**What everyone on the project sees:** all of it — the totals, the allocations, the expected income and every line in the ledger. That is a view, not a handover: the sheet on Drive keeps its own sharing, so a teammate can only open the sheet itself if you have given them access there too.

**Only the person whose Drive holds the sheet can change anything** — add a line, edit one, delete one, or take the budget off the project (the **✕**). This is not a policy Little Gerry invented; a colleague's edit would be refused by Google Drive itself.

Taking a budget off a project, or deleting the project, never touches the budget or the sheet. The sheet exists whether or not a project claims it.

A shared project on the hub has a Budget tab of its own, and budgets created there are held on the hub beside the project, so everyone on the project sees the same figures. The sheet still lives on the owner's Google account, so on the computer that made it the owner gets the full ledger controls — add, edit, delete, tick an allocated line as spent, collect invoices — and each change goes to the sheet on Drive and then to the hub copy everyone reads. **Update from Drive** picks up edits made straight in Google Sheets. On another computer, or for anyone else on the project, the tab is a view.

**How a budget on a shared project works.** The Google Sheet is always made on your own computer, under your own Google account, because the hub has no Google account of its own and never will. What travels to the hub is the finished budget — its name, its allotment and every line of its ledger — for everyone on the project to read. The rows are edited on the **Budgets** page or in Google Sheets, and **Update from Drive** on the project's Budget tab sends the new figures up. Only the person who created the budget can do that; from anyone else's computer the sheet cannot be read at all.

**Sharing a budget you keep on this computer.** If you already have a budget that has never left your machine, **Add a budget** on a shared project offers it under **Or share a budget from this computer**. You are warned before anything moves, and the warning is the honest one: everyone on the project will be able to read its title, its totals and every line of its ledger, and taking it off the project later does not un-see it. The sheet on Drive stays yours; only the figures are copied.

#### Getting invoices onto a budget

Open a budget's ledger and, if the sheet is yours, you get **Where invoices come from** underneath it. The same three ways in are on the **Manage Budgets** page and on a project's Budget tab, because it is the same job either way.

**Watch a Drive folder.** **Link invoice folder** or **Link receipts folder**, paste the folder's link, and Little Gerry reads what is in it — she never modifies, moves or deletes any of your files. Tick **Daily** to have it read once a day, or press **Read now**. Each pass handles a few files at a time and tells you how many are left for next time.

**Search the inbox.** **Check now** looks through the mail that has arrived since the last check for invoice-like attachments, however long ago that check was; the first time, it goes back 30 days. Each attachment is opened and the vendor, the date and the total are read off it, so an email that only says "invoice attached" still counts. Tick **Daily** to have it happen on its own. Accepting one of these files the attachment into your linked invoice folder as well as logging the line.

**Hand one over.** **Choose a file** takes a PDF, a photo, a scan or a CSV — an invoice or receipt that arrived on paper, or from somewhere Little Gerry cannot reach. Or drag files from your computer, or a link from Google Drive, and drop them anywhere on the ledger, on the panel, or on the list of invoices already found. She reads the vendor, the date and the total off it. **The file itself is not kept**; only the figures, and only as something waiting for you to confirm. The same invoice offered twice is recognised rather than counted twice.

**Nothing reaches the sheet without you.** Everything found appears in a list underneath with **Accept** and **Dismiss**, or **Accept all**. Until you accept, not one figure has been written. A total read wrongly off a bad scan is a real possibility, which is exactly why you are asked.

**New categories are added to the sheet.** If an invoice names a cost your budget was never set up for, that category is marked **new** in the list and is added to the sheet's Categories tab — with no cap — when you accept. Before, the category was quietly stripped off and the line landed uncategorised.

All of this needs the Google account on your own computer, so on a shared project the work happens there and the updated figures are sent up afterwards. On a budget somebody else added, the panel says so rather than offering you buttons that could not work. A linked external sheet cannot be written to at all, so it says that instead.

#### Archiving and deleting a project

Both live on the **Overview** tab, under **Archive or delete**.

**Archive** hides the project from the project list without losing anything. Anyone who can edit the project can archive it, and the same button reads **Bring it back** afterwards.

**Delete** cannot be undone. You must type the project's name to confirm. It removes the project, its tasks, its canvas, its timeline, its links, its member list, its pinned material and its conversation with Gerry — for everyone on the project, not just for you.

**Only the owner can delete a project.** A company-visible project makes everyone at the firm an editor, and destroying everyone's work is not an editing decision.

**Budgets survive a delete.** A budget is a link to a Google Sheet that exists whether or not a project claims it, so the project lets go of it and the sheet is untouched.

#### Asking Gerry about a project

Gerry can see every project you can open, on this computer and shared on the hub, and she can file a task under one — just name the project when you ask.

**Ask her to add a whole list of tasks at once.** Paste the line items from a contract, or describe the milestones, and say "add these to *Pilot Build Phase 1*". She writes them in a single go — titles, descriptions, statuses, priorities, due dates, start and end dates, milestone flags, and sub-tasks that name their parent from the same list. If one line is wrong she tells you which and writes nothing at all, so you never end up with half a contract in the project.

**Ask her for sub-tasks under a task you already have** — "break *Site preparation* into steps" — and they go under that task. If two tasks answer to the name you used, she asks which one you meant and writes nothing until you say. If none do, she creates that parent and tells you she did. **Existing tasks can be moved too** — "put the four head tasks under *IQT Projects*" — in place, keeping each task's id and history; "make *X* a top-level task again" undoes it. She refuses a move that would put a task under one of its own sub-tasks.

**Ask her what is in a project** and she reads the whole task list back, sub-tasks indented under their parents, not just the tasks with your name on them.

All of that works on a shared hub project as well as a local one, and so do the timeline, scheduling a task's dates, and putting a note on the project's canvas.

**In a shared project's Chat tab, Gerry works from your machine.** She has your Knowledge Base, your Google account, your files and your budgets, exactly as she does anywhere else in the app. The hub keeps the conversation so the rest of the project can read it, and it is brought up to date each time you open the chat and after every answer.

> **What this means for what you share.** An answer Gerry gives inside a shared project can draw on your Knowledge Base and your Google account, and that answer is then stored on the hub where everyone on the project can read it. The documents themselves are never copied to the hub — only the messages. If something should not be repeated to the project, do not ask about it there.

#### The Timeline

Every task in the project draws as a bar on a time scale. Switch between **month**, **week** and **day** with the zoom buttons.

- **Move work** — drag a bar sideways.
- **Change how long something takes** — drag either end of a bar.
- **Say what waits on what** — drag from the handle on the right of one bar onto another bar. The second task now waits for the first, and the chart reschedules.
- **Mark a milestone** — a milestone has no length and draws as a diamond.

A task now has a **start** and an **end** as well as a **due date**. The due date keeps its old meaning: the date the work must be done by. The start and end are when it is actually worked on.

From those dates and links Little Gerry works out the schedule: the earliest and latest each task could run, how much **slack** it has, and which tasks are on the **critical path** — the chain where a day lost is a day lost to the whole project. Critical tasks are highlighted; anything that has run past its date turns red.

A link that would make two tasks wait on each other is refused rather than saved, with a message saying so. Viewers see the chart but cannot change it.

#### Tasks

The **Tasks** tab is where a project's work is made and kept. It works the same way whether the project lives on this computer or on the hub.

Type a title and press Enter, or open **More** first to set the due date, priority, assignee, description, start and end dates, tags and whether it is a milestone — the same form as everywhere else, locked to this project. Click any row to open it: everything you set on the way in can be changed, plus a progress figure, and there is an **Add a sub-task** box and a **Delete**. Adding a sub-task folds the parent back up so you can see what you just made.

A field can be emptied as well as filled — clear a due date or set the assignee back to *Nobody yet* and it sticks.

**Sub-tasks sit indented under their parent**, whatever their own status, with an arrow on the parent to fold them away and a count when they are hidden. A sub-task is never listed twice.

**Every row carries its status as a coloured left edge** — grey for to do, blue for in progress, violet for in review, green for done, red for cancelled and pale grey for backlog — so you can read the state of a list without reading the words. **A task card on the canvas uses the same colours** around its border. Two things compete for that border, so schedule comes first: a card running late or nearly due keeps its amber or red ring, and a card you have coloured yourself keeps your colour.

Tasks group under the status of their top-level row, each heading carrying a count and collapsing when you click it. Sort the whole list by order, due date or priority. A task past its due date shows its date in red.

**Drag a row onto the canvas** to put it on the board.

Whoever can edit the project can add and change tasks. A viewer sees the list and nothing else. Work made in a shared project is held there: it can only be changed from that project, and only its owner can release it.

#### Room

The project's room: its goal, everything it has been given to work with, and its journal, in one tab. Like the Tasks tab, it works the same on a local project and on a hub project.

**What this project is for** sits at the top. Click the line and write; it is the same goal Gerry reads back to you in the project's conversation.

**Pinning.** Choose a kind from *Pin something…* and a browser opens on what you already have: knowledge base documents, Drive files, generated files, saved pages, notes, tasks, budgets, regulatory documents, email threads and Odoo records. Tasks and budgets are offered from this project. **Add a file** takes a file straight off your computer, stores it and pins it in one step.

Pins are grouped by kind with a count on each group. The ones that have somewhere to go carry an open link. The bin removes a pin — it unpins it from the project and does not delete the thing itself.

**Drag a pin onto the canvas** to put it on the board, the same as a task or a budget.

**The journal** is the project's running record — what happened, what was decided. Type a line and press Enter. Gerry reads these back when you work in the project's conversation.

**One thing files cannot do.** A document's contents are encrypted with a key held on the computer that added it. On a project shared with other people, everyone sees the pin and its name, but only that computer can open the file. Pins that work this way say so on the item, rather than letting you find out by clicking. **Drive files and saved pages open for everyone** — a Drive file opens for anyone the file itself is shared with, which is Google's business and not the project's. An email thread is the exception among links: it opens in the mailbox it came from and nowhere else.

A viewer sees the room and cannot change it.

#### The Canvas

An endless whiteboard for thinking a project through. Pick a tool from the bar in the top-left, then click the board to place something.

**More than one canvas.** A project starts with one canvas. The strip above the board lists them; **+ Canvas** adds another (you name it), double-click a name to rename it, and the bin beside the open canvas deletes it — only when the project has at least two, and only after you confirm. Deleting a canvas removes the notes, shapes, pictures and arrows on it; the tasks, documents and budgets its cards pointed at are untouched. The canvas you had open is remembered per project. Gerry works the same way: `read_canvas` names the other canvases when there are several, and every canvas tool takes a canvas name ("put a sticky on the Risk map canvas").

- **Sticky note**, **Text**, **Shape** and **Frame** for your own material. Pick a colour from the same bar, or change it afterwards — see below.
- **Draw** for freehand pen, pressure-sensitive if your device reports it. **Erase** removes whatever you click.
- **Images** — paste one with Ctrl+V or drop the file onto the board, on your own projects and on hub projects alike. Pictures are encrypted on your machine like every other document; on a hub project they are stored on the hub for everyone in the project.
- **Text** — copy a passage from anywhere, press Ctrl+V on the board, and it lands as a text box in the middle of your view. Turn it into a note or a shape afterwards if you want one.
- **Right-click the empty board** to place something exactly where you clicked.

**Copying out of the chat panel.** Highlight a passage of Gerry's answer and right-click it. **Copy** puts it on the clipboard; under **Add to the canvas as** you choose **Text**, **Sticky note** or **Shape**, and it goes straight onto the open board. Right-clicking in the message box adds **Paste**. The canvas choices are only offered while a project's canvas is open; elsewhere the menu says *none open*.

**Changing how something looks.** Select anything and a panel opens under the toolbar. It changes fill, line colour, line thickness, dashed or solid, text colour, text size, bold and fade — at any time, not only at the moment you place something. Select several items and it changes all of them at once; where they disagree, the panel says so rather than flattening them.

**Moving several at once.** Drag a box around what you want, or hold Shift and click each one, then drag any of them and the whole selection travels together and stays where you put it. A snap nudges the group as a whole, so it keeps its shape.

**Selecting text inside a card.** A plain press-and-drag on a note, text box or shape moves it. Double-click the text first (or select the card and press Enter) and the card lets go: a drag then selects the characters, for copying or replacing. Escape, or clicking anywhere else, hands the card back.

**Shapes hold text.** Double-click a shape and type inside it. A shape can be rounded, square, an ellipse, a diamond or an arrow, and you can turn one into another from the panel. To put a shape around something already on the board, select it and choose **draw a shape around** — from the panel or from the right-click menu.

**An unfilled shape does not block what is under it.** Draw a box around a text box and the text box is still yours to click; grab the shape by its border. If you want a shape that does block — a solid block of colour — mark it **solid** in the panel.

**Boxes grow as you type.** A note or text box that runs out of room gets taller rather than giving you a scroll bar. Drag its resize handle to set a height yourself and it stays exactly where you put it. You do not have to land exactly on the border: the corners and edges have an invisible margin around them, and it stays the same size on screen however far out you are zoomed.

**Real work goes on the board too.** The **pool** on the right lists everything the project holds — its tasks, its budgets, its documents, bookmarks, files and email threads — grouped by kind with a count on each group and a filter box at the top. Drag one onto the canvas, or click it to drop it in the middle. Tick **Show what is already placed** to put a second copy of something down. Those cards are live: a task card turns red when it is overdue, a budget card shows what has been spent against its allotment and turns amber as it nears the limit, and a card whose item has been deleted says so. **Double-click a card** to open the real thing behind it.

**A task card is the task.** Change the status on a task card and the task changes with it — the Tasks tab, the timeline and the project's counts all follow.

**Standing back folds the detail away, a layer at a time.** Zoom out and the board collapses in stages: the deepest sub-tasks fold into their parent first, then that parent folds into its own parent, until at the far end a whole project is one card. Each card that has swallowed something shows a count of what is tucked underneath — "+7". They fly into the card that took them and shrink away rather than blinking out, and come back the same way when you zoom in. Click the count to open one family while the rest stay folded, so you can look into a single task without losing the wider view; it stays open until you click it again or zoom back in past the first stage.

Notes, shapes, text boxes and links fold too, one stage earlier than the work does, into the task card they are joined by a line to — or into the nearest task card if they are joined to nothing. So the decoration clears first and the plan stays readable. Opening a card lasts for the zoom you opened it at: move a stage further out or further in and the board goes back to folding on its own.

**Make the board behave your way.** The gear at the end of the canvas toolbar opens the board's settings: switch **folding off** altogether, choose the **zoom at which folding starts** and **how much earlier each deeper level folds**, set the **mouse-wheel zoom speed** and how much it is **smoothed** (or none), and set the **default text size on task and reference cards**. Pick a card and the **Text** row of the style panel sizes just that one, the same way it does for notes and shapes. These settings are remembered on this computer; **Reset** puts the defaults back.

**The canvas and the timeline are one plan.** Drag a line between two task cards and it becomes a real dependency — the timeline reschedules and the critical path moves, and the board tells you it has done so. Delete the line and the dependency goes with it.

**Joining two tasks files one under the other.** That same line also makes the second task a sub-task of the first, so the Tasks tab, the timeline and the folding all agree with what you drew. **Or just drop one card on top of another** and the line is drawn for you — land the middle of the card you are dragging inside the card you are dropping it on. Little Gerry will not let you make a task the parent of something it already sits under. Remove the line and the task goes back to whichever other line still points at it, so Ctrl+Z puts the board back exactly as it was.

Editing:

| Action | How |
| --- | --- |
| Undo / redo | Ctrl+Z / Ctrl+Shift+Z, or the arrows in the toolbar |
| Duplicate | Ctrl+D |
| Copy / paste | Ctrl+C / Ctrl+V. Copy something outside the board and Ctrl+V pastes that instead |
| Delete | Delete or Backspace |
| Type in the selected item | Enter. Escape stops. Double-click does the same |
| Fit everything on screen | Ctrl+0 |
| Pick a tool | V select, S sticky, T text, R shape, F frame, P pen, E erase |
| Bring to front / send to back | Ctrl+] / Ctrl+[, or the panel |
| Reach something buried | Alt+click the same spot repeatedly to step down through the stack |
| Align and even out spacing | Select two or more items; a bar appears at the bottom |
| Everything else on one item | Right-click it |
| Snap | On by default: a dragged item lines up with its neighbours and a pink guide shows where. The grid button switches to an 8-pixel grid instead |

Freehand ink is decorative. It is stored and drawn and nothing more — never searched, and never read back to Gerry. A drawing is for the people in the room.

**Gerry can work on both.** Ask her for a project's timeline, to schedule a task, to make one task wait on another, or to put notes on the canvas and link them. She can also **read what is on the canvas** and **change a note** — "add 'check the tolerances' to the Risks sticky", "rewrite the Ideas note as…" — finding the note by its heading or a few words from it; if two notes match she lists them and asks. Asking her to link two task cards sends her to the dependency tool instead, so the loop check always runs.

#### How a project fits with other work

Projects rarely stand alone. On the **Overview** tab, under *How this fits with other work*, link this project to another. Four relationships are available, and each reads as a sentence:

| Link | Meaning |
|------|---------|
| **Depends on** | This project waits for the other one |
| **Gates** | The other project waits for this one, and specifically for a milestone in it |
| **Runs alongside** | The two happen at the same time, with no order between them |
| **Is part of** | This project is contained by the other |

A link shows on both projects, worded from each one's point of view. You need editor rights on the project you are linking from, and access to the project you are linking to.

**Gates.** A gate is the only link that carries a condition. When you create one, pick a milestone in this project; the other project is waiting for it. The gate closes on its own the moment that milestone is marked done, and the owner of the waiting project is notified. Reopen the milestone and the gate reopens. Cancelling the milestone does **not** close the gate — the thing being waited for is never going to happen, so the gate stays open for you to deal with.

If the wait no longer applies, **waive** the gate. A waived gate stops flagging anything and is left alone by the automatic checks until you reinstate it.

**On the timeline,** each gate draws as a vertical line on the day it opens, labelled with the milestone. Any task scheduled to start before it is outlined in amber. Gates never move your dates: the milestone belongs to somebody else's project and may slip or be waived, so the timeline shows you the clash and leaves the decision to you.

**Loops are refused.** If a link would make a project wait, however many steps round, on itself, Little Gerry rejects it and names the projects in the loop.

**A link is not access.** It does widen what Gerry may read: working in this project's conversation, she can see a linked project's goal, its next milestone and whether its gates are clear. She cannot read its tasks, documents or conversations. If you need something from inside a linked project, open that project.

#### The Portfolio

**Projects → Graph** (the third view on the Projects page).

Every project you can see, on this computer and on the hub, drawn as a card and laid out left to right by what waits on what. Hub projects carry a small **hub** pill. Each card carries the project's goal, how much work is open, how much is late, how many gates are still open, and the next milestone with its date. Dependencies and gates are arrows; parallel work is a dashed line; an open gate's arrow moves. Double-click a card to open that project where it lives.

A project you cannot see is not on the graph at all. A link running into one is shown without a name, and the header counts them: the kind of relationship is not a secret, but the name of the project on the other end is.

The Portfolio is a view, not an editor. Links are made inside a project, where the person making one has the rights and the context.

#### Who can see a project

Set on the Overview tab. Only the project's owner can change it.

- **Private** — you and nobody else. Other people are not shown the project and are not told it exists.
- **Shared** — the people on the member list, each at the role you gave them: owner, editor, commenter or viewer.
- **Company** — everyone signed in to Little Gerry at your organisation, and **they can edit it**. Opening a project to the firm invites the firm to work in it: anyone can change the canvas, the tasks and the timeline, and can take custody of work. It is a standing setting, so it stays open until you change it. If you want the firm to read a project without touching it, share it with named people as viewers instead. Owner-only decisions — visibility, the member list, releasing held work — stay yours.

New projects start private. Sharing controls who can open a project; it is separate from what Gerry is allowed to read.

**These settings only mean something on the hub.** A project made on this
computer is in this computer's database and no other, so there is nobody for it
to be visible *to*. Such a project shows **Not shared yet** however it is set,
and the People panel offers to move it to the hub instead. See *Sharing a
project with someone*, below.

#### Sharing a project with someone

Where the project lives decides what this panel can do.

**A project on this computer cannot be shared where it is.** Nothing on this
machine is reachable by anyone else, so the **People** panel does not offer a
member list — it offers **Move to the hub**. Choose who it should reach:

| Choice | Who ends up able to open it |
|--------|------------------------------|
| **Only the people I name** | Nobody, until you name them on the hub. Nobody else at the firm sees it or knows it exists. |
| **Everyone at the firm** | Anyone signed in can find and open it. |

Its tasks — with their sub-task structure — its canvas boards, its pinned notes
and anyone you had already added all go with it. The copy on this computer is
**archived, not deleted**, and you are taken to the hub copy. Work in that one
from then on.

If you had already added people to it before moving, the panel names them and
tells you they cannot see any of it yet. Moving the project takes them with it.

**On a hub project**, the **People** panel lists everyone on the project. If you
own it, you can change that list.

**To add someone,** pick them from the list of people at your firm — the same list Team chat uses — choose what they should be able to do, and click **Add**:

| Role | What it allows |
|------|----------------|
| **Can view** | Open the project and read it. Change nothing. |
| **Can comment** | Read it, and leave comments. |
| **Can edit** | Do the work: tasks, canvas, timeline, material, notes. |

Ownership is not on that list. Handing a project over is a different act from sharing it, and it is not done from a dropdown.

**The list shows people who have signed in at least once.** Choosing a name puts the role on the account they actually use, so they see the project the next time they open Little Gerry. **Someone else, by email…** is there for an address that is not listed yet; it has to match an account that exists, and if nobody has signed in with it you are told so rather than the role going to no one. If a name in the panel is marked **never signed in**, that role is parked on an account nobody uses — remove it and pick the person from the list.

**Adding someone grants a role. It does not grant a way in.** They still sign in as themselves, and are still checked at sign-in, every time. For that reason only addresses at your firm can be added — the same list of domains that governs signing in governs sharing, so the two can never drift apart.

To change what someone can do, use the dropdown beside their name. To take them off, click the **✕**; they lose access immediately. The owner cannot be removed or demoted here: a project is never left without one.

**What a shared project carries.** Tasks, canvas, timeline, links and the workroom conversation all travel with it. **Attached documents do not.** Documents are encrypted on the computer they were added to, under a key held by that computer, and cannot be read from another install. If someone else needs a document, send it to them the way you normally would. This is a deliberate limit, not an oversight.

#### Creating a project on the hub

If this computer is connected to the hub (**Settings → The hub**), **New Project** asks where the project should live:

- **On this computer** — yours alone. Nobody else can reach it.
- **On the hub** — others at the firm can be brought in.

The same form asks who should be able to see it. A project made on the hub is the one to use for work you intend to share; a project made on this computer stays here, and adding people to it only reaches people who use this machine.

Your existing workrooms are now projects. Each one kept its title, goal, pinned items, journal and conversation — you now reach them through the project they belong to.

### Creating tasks from Meeting Notes

After summarizing a meeting, click **Extract Actions** → select action items → **Create N Tasks** to add them directly to the board.

---

## The Hub

Your Little Gerry install is yours. The **hub** is the one shared server where the firm keeps the projects it works on together. Connecting lets you see that work from your own machine.

### Connecting

Go to **Settings → The hub → Connect to the hub**. A browser window opens; sign in with your work Google account. You do this once per computer.

If the button is greyed out, this machine hasn't collected the hub sign-in details yet — connect Google first (**Settings → Google Workspace**), then reopen Settings. There is nothing to download or paste in; the app fetches what it needs from the firm's Drive by itself.

You sign in as yourself, not as the app. Everything you look at and everything you change on the hub is recorded under your name.

### Seeing shared work

Open **Projects**. Once this computer is signed in to the hub, the list headed **On the hub** comes first — your projects and the ones the firm has shared with you, with the totals above it and the account you're signed in as. Anything still kept only on this computer is listed below under **Still on this computer**, with a pointer to *Move my work to the hub*. Open a hub project and you get the same project space as a local one — overview, canvas, timeline, tasks, budget, material and chat — marked **On the hub**.

### Moving your work to the hub

The hub is where your work is meant to live now, so it is there from any browser when you travel. After an update, if you are connected to the hub and still have projects or tasks on this computer, Little Gerry offers to move them — listing exactly what would go. **Move everything to the hub** sends each project through the same path as a project's own *Move to hub*; tasks that belong to no project arrive inside a private project called **My tasks**. Private projects stay private on the hub. The copies on this computer are archived once the hub has them, never deleted. **Not now** asks again after the next update; **Don't ask again** stops asking. The same offer is under **Settings → The hub → Move my work to the hub…**.

Chat history now travels (see *Pick up where you left off* under Chatting with Little Gerry); the knowledge base and meeting notes stay on this computer. New projects go on the hub by default while you are connected to it, and so does **a new task with no project** — from the Tasks page, from a meeting's action items, and when Gerry makes one. Pick a project and the task goes wherever that project lives.

**Gerry reads the hub from this computer.** Ask her what your tasks are and she lists the ones on this computer and the ones on the hub, each hub row with its id; she can mark them done, change them or delete them by that id. The archived copies the move left behind are not read back.

### When the hub can't be reached

Little Gerry never keeps a copy of hub work on this computer, so when the hub does not answer there is nothing to fall back on — and the app says so rather than show a shorter list. An amber bar under the service chips reads **The hub can't be reached**, gives the reason the app got back (no route, sign-in expired, and so on) and what it means: your projects, tasks, budgets and Team are missing from the lists and cannot be changed until the hub answers. Work kept only on this computer is still there. The app asks again every 30 seconds; **Try again** asks now. The **hub** chip in the service bar turns red with *signed in, but the hub is not answering*, and the Tasks and Projects pages say the hub did not answer instead of "no tasks".

**Shared work shows up everywhere your own work does.** The Tasks board, the Calendar, the Dashboard's agenda and overdue list, and the Portfolio graph all list hub tasks and hub projects alongside the ones on this computer, each marked with a small **hub** pill. Change a hub task's status from the board, open it in the task drawer, drag it across the kanban — the change goes to the hub. A task can only be moved into a project that lives where it does: local into local, hub into hub. With a project filter set on the Tasks page, **New Task** creates the task in that project, wherever it lives.

The tabs all work there. Two things differ:

- **The conversation is held on the hub**, so it is shared by everyone on the project. It opens in the app, and the list on the left shows this computer's own conversations with an **On the hub** section beneath them for the shared ones you started. The attachment box belongs to this computer's own chats and is not shown.
- **Material pinned to a hub project lives with the project**, not in your Knowledge Base. Everyone on the project sees every pin. A pinned file whose contents are encrypted on the computer that added it says so — see *Material* above.

If a project you expected isn't listed, either it hasn't been shared with you or your hub connection has lapsed — reconnect from Settings.

### Nothing is copied down

Shared work is read from the hub every time it's drawn on screen. There is no local copy to fall out of date, and **Disconnect** leaves nothing from the hub on your computer.

### Using the hub from a browser

Away from your own computer, open the hub's address in any browser and sign in with your work Google account. You get the shared half of Little Gerry: every project on the hub with its tasks, timeline, canvas, budget and chat, **Team** for talking to colleagues, and the Waiting-for-you list of hub notifications. The Projects page lists hub projects only, and a new project made there goes on the hub.

What is *not* there is anything kept on your own computer: the knowledge base on your PC, meeting capture, and any budget that has not been sent up. Your conversations with Gerry **are** there — each one your PC has carried up — and whatever you say to her on the hub is waiting on your PC the next time you open that conversation. A notice at the top says so on your first visit, and **Settings → The hub** reads *You are on the hub*. To use Drive, Gmail and Calendar from the hub, connect your Google account under **Settings → Google Workspace** — that grant is yours alone and separate from the one on your PC.

**Odoo on the hub.** The Odoo connection is per person on the hub as well: open the hub's **Odoo** page and paste your own API key (the same one you use on your PC; the key stored on your PC does not travel). Once connected, the bank balance shows on budgets on the hub and Gerry there can read Odoo for you.

### On a phone

Open the hub's address in the phone's browser and sign in with your work Google account — the same sign-in as on a computer; there is no app to install. Below about 770 px wide the app switches to a layout made for a phone:

- **Gerry first.** The phone opens on a conversation with Gerry by voice: a large microphone, what was said underneath, and a small box to type instead. Tap the mic and talk; pause and she answers aloud, then listens again. Tap again to stop. It is today's conversation — the morning's thoughts and the afternoon's questions sit together, and tomorrow starts a fresh one (**New** starts one now). Voice needs the Google key set under Settings → AI → Voice, and the browser will ask for the microphone once.
- **Everything else is behind the menu** (☰, top right). The top of it is what needs a glance — **Gerry**, **Today**, **Waiting for you**, **Notes**, **Team**, **Tasks**, **Conversations** — then the rest of the rail (Projects, Mail, Knowledge, Calendar, Compliance, Finance), notifications for this device, Settings and Sign out. The menu button carries the same count as the desktop bell plus unread Team messages, amber when a decision is pending.
- **One column.** Where the desktop shows two panes side by side, the phone shows the list first and opens the item full-screen with a way back: Gerry's conversations, Team channels, the Inbox, Budgets. Inside a project or a conversation the header has a Back chevron; on any other page it goes back to Gerry.
- **One header.** The phone's own header names the page, so pages do not repeat their title and explanation underneath it; card padding and headings are tighter; the graph view of Projects, the Kanban board and the project statistics cards are desktop views and do not appear. The New button sits on the first row beside the section switch.
- **Today on a phone** is a short list: a **Waiting for you** line with the counts (tap it for the list), **Overdue**, **Today** (calendar, tasks due, meetings), **Due this week**, the briefing folded under a heading you tap to read, and **Ask Gerry**.
- **Ask Gerry** from a task or project opens the conversation itself; there is no side panel on a phone.
- **Gerry answers for a phone:** the answer first, short, one line per item, never a table, with an offer to go deeper when there is more.
- **Take a note by talking.** Say "note that…", "remember…" or "jot down…" and Gerry keeps it as a private note, confirming in a line. They are under **Notes** in the menu; see [Notes](#notes).
- The Tasks page is always the list (the board is a desktop view); the Knowledge Base picks its category from a menu; controls that only appear on hover on a computer are always shown.

**Add it to your home screen.** A one-time card shows how: on iPhone, **Share → Add to Home Screen**; on Android, the browser menu's **Install app** or **Add to Home screen**. It then opens full-screen with its own icon. On iPhone this is also what lets notifications reach you.

**Notifications on this device.** In the menu on a phone, or **Settings → Connections → Notifications on this device** in any browser on the hub, turn the switch on and allow notifications when the browser asks. From then on the things that ring the desktop bell — Team mentions, approvals waiting for you, tasks falling due, Gerry's suggestions — arrive on that device even when the page is closed; tapping one opens the right place. **Send a test** checks it lands. Each device is its own subscription: turning it off on one leaves the others alone, and a device that stops answering is dropped by itself. Works in Chrome, Edge and Firefox on Android and on laptops; on iPhone only once Little Gerry is on the home screen and opened from there (iOS 16.4 or later), and without action buttons. If the switch says the browser has blocked notifications, allow them in the browser's site settings for the hub and come back.

Tablets, iPad and Android alike, get the desktop layout.

**Gerry on the hub.** Chat works there too, with your own Google grant for Gmail, Drive and Calendar, the hub's projects and its knowledge base. She has no access to what is on your PC.

**Your budgets on the hub.** Every budget you own is copied to the hub whenever you open the Budgets page or change a budget on your PC, and from **Settings → The hub → Send my budgets to the hub**. On the hub they read and write the same Google Sheets under your hub grant.

### Work made in a shared project stays there

Anything created inside a **shared** or **company** project is held by that project from the moment it exists. While it is held:

- only someone with **editor** rights on that project can change it;
- it can't be moved into another project or pulled out into your personal list.

If you try, Little Gerry refuses and says which project is holding it. Releasing something is the project owner's decision, and the release is recorded. Private projects hold nothing — there is nobody to share custody with.

---

## Team

**Team** on the rail is where people talk to people. It lives on the hub, so everyone's computer shows the same conversation; connect to the hub first (Settings → Hub) or the page will tell you to.

Channels are listed on the left, the open thread on the right:

| Channel | Who is in it | How it starts |
|---------|--------------|---------------|
| **Everyone** | Every signed-in hub user | Always there |
| **Projects** | Everyone with a role on that hub project | Pick a project under *Projects › Start…*, or open the project's **Team** tab |
| **Groups** | The people you name | **+ New**, give it a name, tick the people |
| **People** | You and one other person | **+ Message**, pick someone. There is one thread per pair, however many times you open it |

In a thread:

- **Enter** sends, **Shift+Enter** makes a new line. Markdown works (bold, lists, code, links).
- Type **@** and a name to mention someone; they get a row under **Waiting for you → Notifications** that opens the channel.
- The **paperclip** attaches files (up to 15 MB each; drag onto the composer or paste an image also works). Files are kept on the hub and download from any computer.
- The **list icon** links a hub task; the **link icon** adds a web address with a label. Both appear as chips the reader can click.
- Hover your own message for **edit** and **delete**. A deleted message shows "Message deleted" rather than disappearing.
- **Load earlier** at the top pulls older history in pages of fifty.

A group's gear icon renames it, adds or removes people, or lets you leave. A group nobody is left in is archived.

Unread counts show on the Team rail item and beside each channel; opening a channel marks it read. New messages appear within a few seconds — the hub is polled, not pushed.

Gerry is not in these channels. Ask her in her own conversations; Team is for the humans.

---

## Calendar

Displays your local events and Google Calendar events side by side.

- Use **Today** to jump to the current date
- Use **Sync** (top right, visible when Google is connected) to refresh Google Calendar on demand
- Click any day to see that day's events in detail

---

## Gmail (Inbox, Compose & Replies)

Open **Gmail** from the **Communications** area of the home screen. Requires [Google Workspace](#google-workspace) to be connected.

### Reading your inbox

- Pick a **folder** from the folder dropdown to browse any of Gmail's standard folders — **Inbox**, **Unread**, **Starred**, **Important**, **Sent**, **Drafts**, **Archived**, **Spam**, **Trash**, or **All Mail** — or type a search to run a Gmail search (for example `from:acme.com 510k`).
- Use the **sort** dropdown to order the list: **Newest first** (the default — Gmail's own order, so a thread with a fresh reply moves to the top however old the thread is), **Oldest first**, **Sender A–Z**, or **Unread first**.
- **Filter by tag** to see only emails you've filed under a given tag.
- **New mail arrives on its own.** Little Gerry watches your mailbox and updates the list the moment something changes — a new email, a read/unread change, an archive — so you never need Refresh. Each new email also rings the bell (**Waiting for you → Notifications**, "New email from …") and shows a small pop-up in the corner; click either to open the thread. Opening the thread clears its notification. If you have the hub on your phone with notifications on, the same alert reaches your phone. A minute-by-minute refresh stays on as a fallback.
- The list shows the 30 most recent conversations — click **Load 30 more** at the bottom to reach older mail.
- Click a message to open the full thread. The **newest message is shown at the top**, and every message sits on a clean, readable card so text stays legible in dark mode.
- **Opening a thread marks it read in Gmail**, so the highlight on a new email disappears as soon as you've looked at it here. Use **Mark unread** if you'd rather deal with it later.
- **Long threads open collapsed.** Only the messages you haven't read yet are expanded; everything already read shrinks to a single clickable line showing the sender, the date, and the opening words. Click any line to expand it, or click an open message's header to collapse it again.
- **Gerry summarises the rest of the conversation** in a short paragraph above the messages whenever part of a thread is collapsed — what it's about, what was decided, and who is waiting on what.
- If Gerry has drafted a reply for the thread, it appears at the **top of the thread** under “Waiting for your approval” — approve, edit, or reject it right there.
- For each attachment you can **open it in Google Workspace**, open it with your default app, download it, or click **Add to Knowledge Base** to import it so Little Gerry can reference it later.

### Composing and sending your own email

1. Click **New email**.
2. Choose **Write it myself**, fill in **To**, **Subject**, and your message (your Gmail signature is added automatically), and attach files if needed.
3. Click **Send** — the email is sent immediately from your connected Gmail account. Emails you write yourself do **not** need approval.

### Replies and forwarding

- **Reply** or **Reply all** (Reply all pre-fills the other recipients as Cc) directly from a thread. Your own addresses are never included — including any **send-as alias** on your account, so mail sent to an alias doesn't Cc you back into your own reply.
- **Forward** sends the newest message in the thread on to someone else. Add a note of your own at the top; the original is quoted underneath and its **attachments are carried across** (untick the box if you'd rather send just the text).
- You can also ask Little Gerry to draft a reply — the draft appears **right in the thread** for you to approve, edit, or reject before anything is sent. **On a group thread she asks first:** if the message went to other people too, **Let Gerry Draft** offers *Sender only* or *Reply all* (and lists who Reply all would copy) before writing anything. Open the box with **Reply all** and she follows that without asking. The same question appears on a task's **Gerry draft** button. If the reply is about setting up a meeting, she reads the next two weeks of your calendar first and proposes specific free times; the same goes for new emails and drafts written in chat.

### Other actions

- **Mark unread** puts a thread back in the pile so it shows as new again.
- **Move to Trash** to clean up your inbox — available on the open email, and on hover in the list. Deleted mail is recoverable from Gmail for 30 days.
- **Delete** in the toolbar moves every email you have ticked to Trash at once, after one confirmation. Anything that could not be moved stays ticked so you can try again.
- **Draft selected** asks Little Gerry to draft replies for the emails you tick — each drafted reply lands in **Approvals** for your review.

---

## Email Drafts

Open **Gmail** and switch to the **Drafts** view at the top of the page, then **New Email Draft**.

1. Fill in the **topic**, **recipient context**, and any **key points**
2. Click **Generate** — Little Gerry drafts the email using Claude
3. Review and edit the draft

**Who it goes to.** Each card shows To, CC and BCC under the subject; **Edit recipients** opens them for change while the draft is still a draft — add the person Gerry missed, fix an address, move a colleague from To to CC. A draft with nobody in To says so in amber and cannot be submitted until someone is named. (Once submitted, the recipients are edited on the approval card instead.)

When you're ready, **submit the draft for approval** — the card then shows **Approve & Send** and **Reject** buttons right there, so you can send it without leaving the page (it also appears under the bell and in notifications like any other approval). Approving sends the email from your connected Gmail account. If an approved email can't be sent (for example it's missing a recipient), it's returned here as an editable draft with a note explaining why, so you can fix it and resubmit.

> You can also compose and send email directly from the [Gmail composer](#gmail-inbox-compose--replies) without going through drafts.

---

## Meeting Notes

Navigate to **Meeting Notes** in the sidebar.

### Automatic meeting capture

When enabled, Little Gerry watches for video-call apps (Zoom, Teams, Google Meet, and others) and **automatically records the meeting audio while a call is active**, then transcribes and summarizes it into a meeting note — no manual steps.

- Turn auto-recording on or off in **Settings**.
- Audio capture works on **Windows** (system-audio loopback). On other platforms Little Gerry can detect the meeting but can't capture system audio without a virtual audio device.
- A recorder indicator shows when a recording is in progress; you can recover or discard pending recordings from there.
- The note is named after the meeting, not the app that hosted it: **PMI/Hatch High Level Review (External) — Oct 2, 2026** or **PMI Weekly Ops Sync (Internal) — Oct 2, 2026**. The other party comes from the invite's attendees (anyone outside your company domains), the topic from the invite's title; when the invite says only "Meeting" or "Call", or there is no invite, Gerry reads the recording for the topic and the other party, and falls back to "Microsoft Teams meeting — date time" when it cannot tell. The invite's attendees are stored on the note.
- **Where the invite is found.** Gerry looks on your calendar first. If the meeting is not there — most invites arrive by email and sit in Gmail without ever being accepted onto the calendar — she looks for the **invitation in your Gmail** from the last week and reads the attendees from it (the names and addresses inside the invite itself, or the To/Cc of a forwarded one). The consent card and the note say which source the names came from. Only when neither has the meeting does she fall back to the recording.

### Live meeting assist

When a call is detected, a **pop-down asks whether you'd like Gerry to follow along** — nothing happens without your OK, and your choices are remembered as next meeting's defaults:

- **Live transcript & notes** — a docked panel follows the conversation, typically 5–10 seconds behind the audio
- **Decode jargon & acronyms** — buzzwords and industry terms are defined in context as quiet cards in the panel
- **Suggest answers — under NDA** — Gerry may draw on company knowledge for suggested answers and says what she used
- **Suggest answers — NOT under NDA** — Gerry is given **no company data at all** (enforced in the code, not just instructions); answers come from public knowledge only and are badged as such
- **Thank-you email afterward** — drafted from real meeting topics to the other party, landing in Email Drafts for your review. Ticking this option lists the exact **outside attendees** it would be addressed to — from the calendar invite, or from the invitation in your Gmail when the meeting is not on the calendar; the card says which. Colleagues on any company domain are CC'd, never addressed. If no outside attendees are found — or the invite names the wrong people — type the addresses into the box on the consent card (Enter, comma or space after each); what you type becomes the To:, and the greeting uses the names in those addresses ("Jane/Pat,"). Leave it empty and the draft is created with an empty To: for you to fix on the card with **Edit recipients**. The draft never greets you or a colleague, and carries your configured signature. The panel announces the drafting the moment the call ends, and the finished draft rings the notification bell with a link

The pop-down shows a best-effort NDA check ("NDA possibly on file: …") but **you** confirm the posture. Cards are whispered suggestions on your screen — Gerry never speaks or sends anything during a meeting. The full recording still becomes a normal meeting note at the end, and you're responsible for any consent-to-record requirements where you are. Names from your calendar are fed into transcription and reconciled afterward, so companies and people transcribe correctly ("In-Q-Tel", not a phonetic lookalike) — the wrap-up notes anything auto-corrected.

**No thanks means no.** Decline the pop-down and this meeting is left alone: any recording that had already begun (auto-record on) is stopped and discarded, nothing is transcribed, and the card does not return for the same call even if the meeting window briefly drops out of view. The next separate call is asked again.

Recording follows your **current** sound devices. Switch from speakers to a headset (or back) mid-call and capture moves with you within a couple of seconds; unplugging a device pauses that side until a device is available again. The recording, the live transcript and the meeting note carry on as one.

### Ask Gerry about a past meeting

Meetings are reachable from chat, not just from this page. Ask "what did we decide with Acme last week?" or "has anyone mentioned sterilization validation in a meeting?" and Gerry searches your meeting notes and transcripts directly — the meeting does not have to be in the Knowledge Base first. Gerry can also explain how meeting capture works, since it now knows the feature exists.

### Manual transcripts

You can also create a note by hand — click **+ New Meeting**:

1. Paste or type the raw meeting transcript
2. Click **Summarize** — Little Gerry generates key decisions, action items, and next steps
3. Click **Extract Actions** → check off the items you want to track → **Create N Tasks**

---

## Regulatory Documents

Navigate to **Regulatory** to track your regulatory document portfolio:
- Design History File (DHF)
- Instructions for Use (IFU)
- 510(k) submission documents
- ISO 13485 procedures and records

### AI Drafting

Hover over any document row → click **AI Draft**. Little Gerry pulls relevant context from the Knowledge Base and generates professional regulatory content. Always review AI-generated regulatory content before use.

---

## Word Documents

Ask for a Word document in chat — a weekly update, a briefing, a tech spec, a memo, meeting notes, a report — and it lands on the Generated Files page (and on Drive if you ask).

### Documents, spreadsheets and forms

Three kinds of output, and where each one goes:

| You ask for | You get | Say this for the Google version |
|---|---|---|
| a document, memo, report, notes | a **Word file** (.docx) on Generated Files | "as a Google Doc" / "in Drive" → opens in Google Docs |
| a table, tracker, schedule, comparison, export | an **Excel workbook** (.xlsx): bold frozen header row, numbers that sort and add up, sized columns, one or more sheets | "as a Google Sheet" / "in Drive" → opens in Google Sheets |
| a deck, pitch, briefing slides | **Google Slides** on Drive (a .pptx copy on Generated Files) | — already native |
| a survey, questionnaire, feedback form, RSVP, sign-up | a **Google Form** on Drive, with the editor link and the link to send out | — always a Google Form |
| a chart | a **real chart** (column, bar, line, stacked, pie, scatter) in the company style — inside the Word document / Google Doc where it belongs, or as a standalone image | — the Google Doc keeps the chart |

Office files are the default for documents and spreadsheets because they download, attach to email and live outside Google; ask for the Google version whenever you want to share or edit it in the browser. A file already on Generated Files can be sent to Drive afterwards too — "put that spreadsheet in Drive as a Google Sheet". Gerry only ever reports a Drive link after she has read the file back from Drive, so a link she gives you is real.

Forms need one extra permission the first time. If Gerry says Google was connected before she could create forms, go to **Settings › Connections › Google Workspace**, **Disconnect**, then **Connect** again and tick every box.

### The look

Every ordinary document is set in the **Precisian Medical design system**: Archivo for headings and body, JetBrains Mono for labels, black and white with the one red accent. The title sits over a red rule; sections are divided by hairlines, not boxes; tables have mono column labels over a red rule and hairline rows with no fills; numbered lists are hairline-ruled rows with a red `01 02 03` index; the header and footer are small mono capitals, the footer reading `PRECISIAN MEDICAL INSTRUMENTS · PAGE X OF Y` unless the template says otherwise. A cover banner, when a template calls for one, is a black block with a red mono eyebrow and a white title.

**The fonts travel with the file.** Archivo and JetBrains Mono are embedded in each document, so it renders the same in Word on a computer that has never had them installed, and in Google Docs. This adds about 400 KB to each file.

In this mode the Drive **Style Guide** still governs *structure* and *wording* (sections, headers, footers, metadata fields) but not fonts or colours — the design system is the single source of truth for those, and a font or colour instruction in the guide is ignored for these documents.

### What is exempt

Anything **FDA, QMS, risk-management or regulatory** keeps the plain controlled-document styling it had before (Word's standard fonts, navy/teal accents from your QMS and Technical Files templates): SOPs, CAPAs, 510(k) and PMA material, DHF/DMR/DHR, FMEAs and risk files, design controls and verification/validation protocols, quality manuals, technical files, declarations of conformity, anything citing ISO 13485/14971, IEC 60601/62304 or 21 CFR. Gerry recognises these from the document's title, filename or banner — never from the body text, so a weekly update that mentions a risk is still a weekly update. You can also say it outright: "make this a controlled document" or "use the brand style". The Regulatory page's document wizard is unaffected.

---

## Slide Decks

Ask Little Gerry for a presentation in chat — there is no separate page:

```
Build a 10-slide product briefing on VACTOR for a distributor meeting
Make me a board update deck covering Q3 progress and the regulatory path
Put together a demo deck for the suction pressure work
```

She builds a real PowerPoint file in the company house style — the same black background, red accent and type as the company's own deck — and uploads it to your Drive as native **Google Slides**, so you can edit it like any other deck. It's also downloadable straight from the chat. A deck can be built even with Google disconnected; you just get the file instead of the Drive copy.

### She will ask you one question first

**How should the deck be marked?** This is required and never guessed, because getting it wrong either stamps "confidential" on a deck you're about to show outsiders, or leaves a sensitive one unmarked.

| You choose | Every slide shows |
|-----------|-------------------|
| **Open** | *nothing at all* — deliberately unmarked, for an outside audience |
| **Confidential — Internal** | CONFIDENTIAL — INTERNAL |
| **Confidential — Proprietary Information** | CONFIDENTIAL — PROPRIETARY INFORMATION |
| **Confidential — Trade Secret** | CONFIDENTIAL — TRADE SECRET, in red |

### The layouts

Fourteen slide layouts are available — a cover, section breaks, bullet slides, metric cards, profile cards, comparison grids, milestone tracks, big-number slides and more. They're named for their **shape** rather than a business purpose, so the same set works for a fundraise, a product briefing, a demo or a technical review. Gerry picks the layout that suits each slide's content.

Text is measured and flowed rather than poured into fixed boxes, so a long heading shrinks to fit instead of overlapping what's beneath it.

### Changing the look

The deck's colours, fonts, type sizes and the classification wording come from a doc named **Deck Theme** in the shared **PMI Templates** Drive folder — the same folder that holds your document templates. Edit that doc and the next deck picks it up; no update required. If a line in it is wrong (a colour that isn't a hex code, a type size of 9000), Gerry keeps the built-in value and **tells you which lines she ignored**. The layouts themselves are built in and can't be changed from the doc.

### Editing a deck she didn't build

Give Gerry permission for a presentation (see [Letting Gerry edit a Drive file](#letting-gerry-edit-a-drive-file)) and she can change it in place. She can rewrite the text in a box, **add a new text box**, **add a whole new slide**, delete slides, **remove anything on a slide** (a picture, a shape, a table, a text box), **move or resize** things, **copy pictures in from another deck**, and **put the whole deck in the house theme**.

**She knows everything that is on a slide, and can look at it.** Reading a deck lists every picture, shape, table, line and group as well as the text, with where each one sits. A list says a picture is there, not what it is a picture of, so when that matters she **looks**: the slide (or one picture on its own) is shown to the AI model, which says what it shows — a CAD render, an exploded view, a certification mark, a logo — and reads any words in it. That is how "take the certification marks off" works: she reads the deck, looks at the slides that have pictures, and removes the right ones by name. Looking uses the model set for **Document Extraction** (Claude), and costs a little each time, so she looks at the slides that matter rather than all of them.

**Putting an existing deck in the house theme** ("make this deck look like ours", "do a PMI version of the supplier's deck"). She **makes a copy** of the deck and restyles the copy where it is, so every picture, crop and position stays exactly as it was. What changes: the background, the font, the colour of the text, and anything that would be unreadable on the new background (a white box, a black line, a table). What does not: pictures, where things sit, and text sizes. A colour somebody chose on purpose that still reads — one word in red — is kept. The deck's own built-in theme is changed too, so a slide you add by hand afterwards matches. She does **not** rebuild the deck from its text: that is what used to lose the pictures. The original is untouched; ask for the original itself to be restyled if that is what you want, and Slides' **File → Version history** undoes it. A slide with a photograph as its background keeps the photograph, and only its font changes. The classification mark and page numbers of a deck she builds are not added.

**Copying pictures between decks.** "Put the exploded view from the old deck on slide 4 of this one." Each picture arrives at the same size and in the same place it had, unless you say where it goes. Two things to know: a picture that had been **cropped** in the original arrives whole, in the same frame, because Google does not let a crop be copied (she tells you which ones); and she can add a picture from a public web address, but **not** from a file on your computer or an image file in Drive — paste those into the deck yourself.

**Adding a slide** uses the same fourteen layouts she builds decks from, so a slide added to an existing deck is indistinguishable from one she made at the start. Say where it goes ("add a milestone slide after slide 3") or let her put it at the end. She reads the deck's classification mark off the slides already there and applies the same one — she won't ask again or guess.

**Page numbers are corrected automatically** when you add or delete a slide, so the deck doesn't end up with two slide 4s. She only rewrites numbers in the page-number corner, never anything in the body of a slide.

**She styles new text from the theme, not by eye.** You ask for a footnote, a caption, a callout or a heading; the font, size and colour come from the same Deck Theme the builder uses, so an added box matches the slides around it. She is not able to pick her own fonts or colours here — that's deliberate, and it's what stops an added line looking bolted on.

**She won't cover anything up.** Before adding a box she reads where everything on the slide already sits, and a position that would overlap existing text or an image is refused rather than drawn on top. If you ask for a footnote without saying where, she puts it along the bottom margin, above anything already down there.

Rewriting a box keeps that box's own font, size, colour and spacing — see the note under [Letting Gerry edit a Drive file](#letting-gerry-edit-a-drive-file).

---

## Google Workspace

Navigate to **Settings › Connections › Google Workspace**.

### Connecting

1. Click **Connect Google**
2. Your browser opens Google's sign-in page
3. Sign in and grant the requested permissions
4. Return to Little Gerry — status turns green

### What's available once connected

| Service | What Little Gerry can do |
|---------|--------------------------|
| **Gmail** | Read, search, and tag emails; compose & send your own; reply/reply-all/forward; mark read or unread; move to Trash; summarise and collapse long threads; open attachments — see [Gmail](#gmail-inbox-compose--replies). In chat, Gerry sees what is attached to an email and can read inside the attachments (Word, Excel, PowerPoint, PDF, text, CSV, pictures and scans) — "get the totals from the three invoices on Geof's latest email" works. Signature logos are recognised for what they are |
| **Google Drive** | Browse folders, read files, import to KB; edit a specific file in place once you allow it — see [Letting Gerry edit a Drive file](#letting-gerry-edit-a-drive-file) |
| **Google Docs / Sheets / Slides** | Anything Gerry writes can land on your Drive as a **native Google file** — say "as a Google Doc", "put it in Drive" or "so I can share it" and the Word document, spreadsheet or deck opens in the Google editor instead of downloading. Slides are always native; documents and spreadsheets stay Office files unless you ask — see [Documents, spreadsheets and forms](#documents-spreadsheets-and-forms) |
| **Google Forms** | "Make a form for…" — a survey, questionnaire, RSVP or sign-up sheet with short-answer, paragraph, multiple-choice, checkbox, dropdown, scale, date and time questions. You get the editor link and a link to send to respondents; Google collects the answers in the form's Responses tab |
| **Google Calendar** | Read events, show on Calendar page |
| **Contacts** | Look up contact information |

### Write actions (require your approval)

Sending email or creating calendar events goes through the **Approvals** queue — Little Gerry cannot do these without your explicit sign-off.

### Letting Gerry edit a Drive file

By default Gerry reads your Drive but never changes anything. If you ask her to edit a document — "fix the third bullet in the VACTOR deck", "add a row to the parts sheet" — she asks first:

1. A prompt appears in chat naming **the one file** she wants to edit and why.
2. Click **Allow** and she can edit **that file only**. Every other file in your Drive stays read-only, and the next file needs its own separate permission.
3. Click **Deny** and nothing happens.

What she can edit this way: **Google Docs** (append, find-and-replace, or rewrite), **Google Sheets** (set a cell range, append a row, add a new tab — empty or filled with a header row and data in one go — put a dropdown pick-list on a column or range, or reorder the tabs), **Google Slides** (replace text across a deck, rewrite one text box, add a new text box, add a whole new slide, delete a slide, remove any picture, shape or table, move or resize things, copy pictures in from another deck, or put the whole deck in the house theme — see [Editing a deck she didn't build](#editing-a-deck-she-didnt-build)), and **plain-text files**. PDFs and images are not editable in place — she'll offer to upload a replacement instead.

**She can make a copy to work on.** Ask for "a new version of" a Doc, Sheet or deck and she copies it beside the original and works on the copy; the original is left as it was. The copy is a new file with a new link, which she gives you. If you had already let her edit the original, that carries over to the copy; if not, she asks before changing it.

**Word, Excel and PowerPoint files are converted first.** A `.docx` or `.xlsx` on Drive can't be edited directly, so Gerry makes a Google copy of it and edits that. She does this herself — you are never asked to open the file and pick *Open with Google Docs*. The copy is a **new file with a new link**, which she gives you; **your original is left exactly as it was**, so if you want the changes in the Word file you'll need to download the edited copy. Your edit permission carries over to it automatically.

**One change at a time, and she shows you it landed.** A find-and-replace changes a single place in the document. If the text she's looking for appears more than once — which it always does on a form, where every blank is the same row of underscores — the edit is refused and she lists each match with the words around it so the right one gets picked. This is deliberate: without it, filling in one blank writes the same answer into every blank. After each change she re-reads the document and reports what it now says at that spot, so a garbled edit is caught immediately rather than reported as done.

**Slide edits keep the slide's look.** When Gerry rewrites a text box, the font, size, colour and spacing that box already had are carried over to the new text, so an edited slide still matches the rest of the deck. If a box mixed styles — one word in a different colour, say — the replacement takes the style of the first run throughout.

> **Editing slides needs a reconnect.** Slides access is new in this release, so it isn't in the permissions you granted earlier. Go to **Settings → Google Integration → Connect Google** once and tick every box. *Creating* a deck needs no reconnect.

**Undo is Google's.** Edits are live the moment she makes them; open the file in Drive and use **File → Version history** to see exactly what changed and roll back.

**Reviewing and revoking.** Every file you've allowed is listed in **Settings → Drive Edit Permissions**, with how many times Gerry has edited it and when it was granted. Click **Revoke** to take the permission away — she loses write access to that file immediately.

**Drafts and the QMS folder.** Gerry normally refuses to open anything with "draft" in its name or anything inside the QMS folder. Allowing her to edit such a file lifts that block for that file alone — she can read it and work on it without asking again, because you already named it and clicked Allow. The folder around it, its neighbours and every other draft stay restricted, she still won't cite it as a source in unrelated work, and revoking the permission restores the block straight away.

**Company truth is different.** The files in the Company Truth folder are what every Gerry is told on every question, so only the company's administrator can have them changed.

- **If you are anyone else**, Gerry will not ask for permission and nothing can grant it. She tells you so and suggests you let the administrator know which entry looks out of date, what the newer information is and where it came from. She can draft that message.
- **If you are the administrator**, Gerry asks as usual, but **Allow one edit** covers a single edit to that one file and then ends. The edit goes into Drive, and a card titled **Company truth edited** appears in **Waiting for you → Approvals** showing what the file said and what it says now. **Keep the change** accepts it. **Undo the change** opens a box where you say what is wrong; leave the text below as it is to put the file back, or change it to save your own wording. Gerry reads your reason before she tries again, and she has to ask permission again to do so.
- Gerry cannot copy a company-truth file or put a new file into the Company Truth folder. A new section is added in Drive by the administrator.

Every company-truth edit and every decision on one is in the Audit Trail.

**A note on which files qualify.** Google gives Little Gerry write access to files it created itself. If you allow editing on a file that came from elsewhere and Google refuses, reconnect Google Workspace in Settings and tick every permission box — that widens access to your whole Drive. Google can only widen permissions during a fresh connection, never on a refresh.

### Disconnecting

Click **Disconnect Google** in Settings. Your local token is deleted immediately.

---

## Pipeline

**Mail → Pipeline** is the company's list of leads and opportunities: who you are talking to, where each conversation stands, and what was said. It is one list for everyone, kept on the hub, so this computer has to be connected to the hub (Settings → Connections).

- **Stages** run across the top, each with its count of open leads. Click one to see only that stage; **All stages** shows everything. The **Status** box switches between open, won, lost and all.
- **Search** looks in a lead's title, company, contact, email and details.
- **Click a lead** to open it beside the list. Change its **stage** from the drop-down or mark it **Won** or **Lost**; both are written into its history with your name. Fill in the **next step** and its due date, correct the contact details, and press **Save changes**.
- **History** is everything recorded about the lead, newest first. Type in the box and press **Add** to record a call, what was agreed or what comes next. A note is never edited afterwards; to correct one, add another.
- **Email a lead.** The envelope button at the top of an open lead opens a message to that contact in a popup, here in the pipeline. It is sent from your own Gmail and recorded in the lead's history.
- **Email many leads.** **Email leads** opens on the leads you are looking at (use the stage tabs, the status box and search first to narrow them). Everyone with an email address starts ticked: untick the ones to leave out, or press **Clear** and tick a few. Write the subject and message; `{first_name}`, `{name}` and `{company}` are filled in for each person. **Send a test to me** sends it to you alone. **Review** shows how many emails will go, who is left out, and the first one exactly as it will arrive; nothing is sent until you press **Send** there. Each person gets their own copy and does not see the others. Sending carries on if you close the popup, and each lead's history shows the email once it has gone. An email cannot be taken back once sent. If you write to many people at once, say in the message how to stop hearing from you, and leave out anyone who has asked.
- **New lead** adds one by hand. It starts in the first stage, or in the stage you are looking at.
- **Website inquiries arrive by themselves.** When someone fills in the contact form on the company website, the notification that lands in your inbox is read and filed here within a few minutes: a new lead in the first stage with the person's name, organization, role, email and message, dated when it arrived. If that person already has an open lead, what they wrote is added to that lead's history instead, and the lead moves to the top of the list. Nothing is filed twice, and an inquiry that is already in the pipeline is left alone. Your inbox is only read; the email stays where it is. **Check website inquiries** looks right now instead of waiting. For this to work your Google account has to be connected on the hub (Settings → Connections, in the hub's web app).
- **Ask Gerry.** "Where are we with Riverside EMS?", "who is in Clinical Evaluation?", "what's in the pipeline?" She reads the pipeline and answers from it. She does not change it: moving a lead or adding a note is done on this page.

**Bringing the leads over from Odoo (administrators).** Press **Import from Odoo**. It reads Odoo through your own Odoo connection (set that up first on the Odoo page of the same place you are importing into) and shows what it would bring: the leads, their stages and each lead's notes and recorded changes. Press **Import** to do it. Odoo is only read. You can run it again at any time: it brings anything new and leaves alone everything already here, including leads you have edited since.

---

## Odoo ERP

Open **Odoo ERP** from the home screen to connect your Odoo account.

- The organization URL, database, and your login are pre-filled — you only paste your **Odoo API key**, which is stored **encrypted** on your machine.
- Once connected, Little Gerry can read Odoo data and **propose** ERP actions. Like all write actions, anything that changes Odoo goes through the **Approvals** queue for your sign-off.
- Behind the page is a general **ERP** layer: the company configuration names the providers a build offers and which one is preselected. PMI offers Odoo. A build whose company has no ERP shows a provider picker with **No ERP**; Gerry's ERP tools then say "No ERP is connected" instead of guessing. The first administrator also sees an **ERP** step in the setup wizard. Each person connects with their own key, so the step repeats per computer.

---

## Bank

**Finance → Bank** shows the company's bank accounts as the bank reports them: each account's balance and the transactions that have posted. It appears only where your company has it switched on, and it is kept on the hub, so this computer has to be connected to the hub (Settings → Connections).

- **Only the finance list sees it.** Financial data is shown to the people named under **Who can see financial data** and to nobody else, on this page and through Gerry alike. Being an administrator is not enough. An administrator can start the list while it is empty; after that, only someone already on it can add or remove people. A person has to have signed in once before they can be added.
- **Accounts** lists each account by name and the last four digits of its number, with its balances and the date they are as of. These are the bank's figures at its last close, not a live balance.
- **Transactions** are the lines the bank has posted, newest first: money in is positive, money out negative. **Search** looks in the description, payee, type and reference.
- **Read the bank now** fetches anything new. Gerry also does this herself when the saved figures are more than a day old. Reading twice never creates duplicates.
- **Ask Gerry.** "How much cash do we have?", "what did we pay Acme last month?", "what came in this week?" She answers from the bank's records and gives the date the figures run to. Someone who is not on the finance list is told they do not have access.
- **It only reads.** Nothing on this page, and nothing Gerry can do, moves money or changes anything at the bank. These are bank records, not the accountants' books.
- **Setting it up on a hub (administrators).** The first time, the page asks an administrator on the finance list for the **API key** and **secret** from the company's project at developer.usbank.com. They are checked with the bank, kept encrypted and never shown again; **Change the bank keys** replaces them later.
- **Test data.** While the connection is to the bank's test environment, a banner says so and Gerry says so: the accounts and figures are made up by the bank and are not the company's.

---

## QuickBooks

**Finance → QuickBooks** shows the company's books as the accountants keep them in QuickBooks Online: the financial statements, and the lists behind them. Like the Bank page it appears only where your company has it switched on, it is kept on the hub, and only people on the finance list see it or get an answer from Gerry about it.

- **Connecting (once, by someone on the finance list).** Press **Connect to QuickBooks**. A browser tab opens at Intuit: sign in with a QuickBooks login that can see the company, choose the company and approve. The tab then says QuickBooks is connected and the page fills in by itself. From then on everyone on the finance list reads through that one connection. **Disconnect** removes it.
- **It only reads.** Little Gerry has no way to add or change anything in the books. Intuit's approval screen mentions more than reading because Intuit offers no read-only permission; nothing in Little Gerry uses the rest.
- **Statements.** Profit and loss, balance sheet, cash flow, **Owed to us** (who owes the company and how late) and **What we owe** (what the company owes and how late). Pick the period, or the "as of" day; profit and loss and cash flow can be shown by month, quarter or year.
- **In the books.** Accounts with each balance, vendors, customers, bills, invoices, payments received and expenses. Search looks in every column. A refund, or a payment onto a card, shows as a negative expense.
- **As current as the last posting.** These are the accountants' figures: they include what has been entered and categorised, not what happened at the bank this morning. For the bank's own balance and transactions, use the Bank page.
- **Ask Gerry.** "What was our profit last quarter?", "show spending by month this year", "what do we owe Acme?", "has Riverside paid invoice 1007?" She reads the statement or list and says the period it covers.
- **What it does not show.** Individual paychecks (payroll appears as totals in the accounts) and tax returns (the accountants prepare those outside QuickBooks).
- **If it asks to be connected again.** Intuit ends a connection that has not been used for about a hundred days, or that someone removed from inside QuickBooks. Press **Connect again**.
- **Setting it up on a hub (administrators).** The first time, the page asks for the **client ID** and **client secret** of the company's own app at developer.intuit.com, and shows the address to list there as a redirect URI. They are checked with Intuit, kept encrypted and never shown again; **Change the Intuit keys** replaces them later, for example with production keys.
- **Test data.** While it is connected to a QuickBooks sandbox company, a banner says so and Gerry says so: the books are made up and are not the company's.

---

## Manage Budgets

Navigate to **Finance › Budgets**. A personal financial-management aid — **not** the company's official books.

- **Create a budget** with a title, optional allotment, and categories — it's created as a **Google Sheet in the company's shared budgets folder** on Drive, so every budget lives in one known place. You own your sheet and can open it anytime.
- **One ledger, two surfaces**: add, edit, or delete entries in Little Gerry OR directly in Google Sheets — changes reflect in both. The page refreshes automatically while open, and every edit re-checks the sheet first so nothing gets clobbered.
- **Allotments**: set one and watch spending against it with progress bars (amber at 80%, red at 100%).
- **Plan before there is money — the Estimate**. Every budget has an **Estimate** section above the ledger for the anticipated cost of a government contract, a proposal or a future R&D effort. It is its own tab in the budget's Google Sheet, kept apart from the ledger so a plan is never mistaken for spend; type lines there or add them here, and both stay in step. Each line has an optional **phase** (Base, Option 1, Year 2, CLIN 0001…), a **kind** (Labor, Materials, Travel, Subcontract, Other), a **category** from the budget's own list, a description, and either **Qty × Unit cost** (hours × rate) or a flat amount. Lines group by phase with a subtotal each.
- **The Estimate card.** The summary row starts with an **Estimate** card: the estimate total, and once an allotment is set, how far under or over it the plan is. Estimated figures never enter **Allotment** or **Remaining** — those are for funds actually issued — so a pro forma can be built out in full without moving what you have to spend.
- **Categories are a dropdown.** In the ledger's add and edit rows and in the estimate's rows, pick a category from the budget's list or choose **＋ New category…** to add one on the spot; it is written to the sheet's Categories tab and selected. **+ Category** beside the category chips does the same without adding a line.
- **On a project's Budget tab** the owner has the same **Let Gerry manage entries** switch, the figures re-read the sheet every 30 seconds (and when you come back to the window), and every project tab refetches when you open it. On the canvas, **double-click a budget card** to jump to the Budget tab.
- **Two ways to total an estimate.** **Simple** adds the lines up. **Cost build-up** prices them the way a government cost volume does: labor, then **Fringe %** on labor, then **Overhead %** on labor plus fringe, then the other direct costs, then **G&A %** on all of it — that is the cost — then **Contingency %** as a reserve on the cost, then **Fee %** on cost plus contingency. Switch modes and set the rates in the Estimate section; they are written to the sheet's Settings tab beside the allotment, so the sheet and the app always agree. Type a rate as 30 or 30%; leave Contingency blank for none.
- **When the contract is awarded, commit the estimate.** One button writes every line to the ledger as an **Allocated** row (in Cost build-up mode the fringe, overhead, G&A and fee pools become a row each), and by default sets the allotment to the estimate total — you are asked first, and you can commit without touching the allotment. The estimate stays where it is as the baseline to compare actuals against; the section shows the date it was committed.
- **Estimates with Gerry**: "add 200 hours of mechanical engineering at $95 to the Phase 2 estimate", "what does the SBIR estimate come to?", "switch the estimate to cost build-up with 30% fringe and 8% fee", "the contract came through — commit the estimate". Reading is always allowed; adding, changing and committing use the same **Let Gerry manage entries** toggle as the ledger, and changes and commits need your confirmation in chat. Gerry can also **set or clear the allotment** on request ("clear the allotment", "set the allotment to $250,000") — only that field moves, and she confirms the figure with you first.
- **Four statuses on every line** — **Spent** (money gone), **Allocated** (committed but not yet paid), **Collected** (money in), and **Expected** (invoiced but not yet collected). They live in a **Status** column on the sheet, so you can type them there too. **A blank status means Spent**, and so does a word the app does not recognise, so nothing you already have changes meaning and a typo can never quietly remove money from a total.
- **Set money aside before you spend it**: an **Allocated** line reserves money for something committed. What is left is the allotment less spent *and* allocated, so the page can tell you what is genuinely free to promise.
- **When an allocated line is paid, mark it spent**: the tick on any Allocated row, or check several rows and use **Mark N as spent**. The line becomes Spent, dated today; Allocated falls and Spent rises by the same amount, so what is free to promise does not move.
- **What is in the bank**: where Odoo is connected, a fifth card shows the company's live bank and cash balance beside the budget's figures, with the per-account split on hover and a refresh. It is the company's balance, the same on every budget — what there is to pay commitments with, not the budget's share of it.
- **Track money owed to you**: **Collected** and **Expected** lines are kept apart from spending and are only shown when there are any, so a plain spending budget stays plain. Income never inflates what you have left to spend, and category totals cover outgoing money only.
- **Filter by status** as well as by category — the chips above the ledger show only the statuses actually in the sheet, with a count.
- **Filter and isolate**: tap the category chips above the ledger to filter it (multi-select, live subtotal), or check specific entries and "Isolate selected" to view just those rows for a reference.
- **Let Gerry help**: a per-budget toggle grants Gerry permission to add and edit entries when you ask in chat ("log $89.99 for the torque wrench against Lab Tools"). She files a line under the right status, so "set aside $5,000 for the enclosure tooling" is recorded as **Allocated**, not spent, and "we invoiced them $12,000 last week" as **Expected**. Edits and deletions also require your explicit confirmation in chat. Reading is always allowed, and you can revoke the grant anytime.
- **Create from chat** too: ask Gerry to set up a budget with an allotment and categories — her write permission still starts OFF until you enable it.
- **The budget watches itself**: crossing 80% or 100% of an allotment raises a notification (once per crossing), categories warn when they hit their caps, and the first scan of each month delivers a rollup of last month's spending. Budgets at 80%+ raise a notification you will see under Waiting for you, and room digests report pinned budgets whose totals changed since yesterday. All read-only — nudges never touch your sheet.
- **Invoices connect**: ask Gerry to file an invoice from an email ("file the invoice from Northwind's email") — it lands in the company's invoice folder on Drive for the invoice sheet's daily pipeline. If the amount is readable and a budget matches, Gerry suggests the ledger entry on the Assistant page — accept or dismiss, never silent.
- **Linked folders**: link invoice or receipts folders from Drive to any budget. Gerry scans them read-only — reads each PDF/image/CSV (OCR when needed), extracts vendor, date, and amount, picks a category, and totals what she found. Every document becomes a suggestion you review inside the budget (accept, dismiss, or accept all). Your files are never modified or moved. Open the arrow on a linked folder to see its files one by one — which have been read and what was found on each — and **Read** a single one without waiting for a scan.
- **Add an invoice yourself**: drop PDF, image or CSV files onto the invoices panel, choose them from this computer, or paste a **Google Drive link** (dragging a file out of the Drive tab works too). Each is read for its figures and waits for your accept like everything else. A file from this computer is discarded after reading; a Drive file is left where it is, and if it sits in one of the budget's linked folders it is marked read there so the daily scan does not offer it again.
- **Per-budget automation**: turn on daily folder scans and daily Gmail invoice checks per budget. Accepting a Gmail find files the attachment into your linked invoice folder and logs the entry — nothing ever happens without your accept. The check ignores signature logos and pasted pictures, only proposes a picture when the email states an amount, and never proposes something accepting could do nothing with.
- **Master budgets**: reference any other budget to pull its numbers in — shown live, and optionally as synced "[Budget]" line items in the master's sheet so its totals include the sub-budget on both surfaces. A sub-budget contributes **two** lines, its spend and its allocations, so allocated money stays allocated all the way up the tree.
- **On a project**: attach a budget to a project and everyone on the project can read the whole ledger, allocations included. Only you can change it — see [The Budget tab](#the-budget-tab).
- **Cross-check against Odoo**: every budget has a compare panel — bounce your tracking off live ERP invoices, sales, customers, or bank balances, side by side. Advisory only.
- **Cross-check against Odoo**: ask Gerry to compare a budget's tracking with ERP actuals — an advisory side-by-side, not a reconciliation.
- **Share a budget**: share the Google Sheet with a teammate from Sheets; they paste its link on their Manage Budgets page to follow it read-only.
- **Link an existing spreadsheet** read-only. **Unlinking** a budget never deletes the sheet — it stays on your Drive.

---

## Waiting for you

One list of everything that needs you, in three tabs. Open it from the **bell** at the top of any page, from **Today → Waiting for you**, or from the card on the Today page. The number on the bell is decisions waiting, plus pending suggestions, plus unread notifications — each item counted once.

| Tab | What is there | What you can do |
|-----|---------------|-----------------|
| **Approvals** | Any action Little Gerry proposes that could have real-world consequences — sending an email, creating a calendar event, writing to Odoo — with an AI-generated summary. Also a Knowledge Base document whose Drive source has changed. | **Approve** runs it; **Reject** (with an optional comment) cancels it. Edit a drafted email before approving. For a changed Drive file the buttons read **Update from Drive** / **Keep my copy**. **Clear expired** removes requests that timed out. Every decision is logged in the Audit Trail. |
| **Suggestions** | Gerry's daily-scan suggestions: follow-ups, recommended tasks, imported meeting notes, budget entries. | **Create task** / **Keep** / **File & log** (the accept action depends on the kind), **Already done**, or **Dismiss**. Each one confirms what it did in a toast ("Filed … to …; logged …", "Marked already done") — or says why the server refused. Trust scores, grouping and bulk actions are on the full Suggestions page. |
| **Notifications** | Task assignments and due-date reminders, new approval requests, briefings, documents added. Suggestions are not repeated here — they have their own tab. | Click one to go where it points; **Mark all read** clears the count. |

Approve and Reject buttons appear only while the decision is still open — approve something from the email thread or chat and it disappears from every other surface at once. Reading a notification does not change what you can do about it.

**Nothing comes back on its own.** A suggestion you dismiss or mark already done is not suggested again — not from the same email, not under a reworded title, not from a reply that re-attaches the same file. (Undo is on the Suggestions page if you slip.) An overdue task reminds you once and stays quiet until you have read that reminder and a week has passed.

The old **Approvals** and **Notifications** pages open this list on the matching tab.

---

## Settings

Every section on this page starts collapsed — click a heading to open it. A section you have never changed is outlined in amber with a **Review** badge, which clears as soon as you edit something in it. The badge comes back as **New** only when that section has something genuinely new: a new release for **Software Updates** and **What's New**, or a new model in the catalog for **AI Engine** and **Models per Task**. Opening a section to look around does not clear the badge.

### Profile
Update your display name and password.

### AI Engine
- **LLM Provider** — Anthropic (Claude, recommended), OpenAI, Google Gemini, xAI (Grok), Mistral, DeepSeek, Groq, OpenRouter, or Ollama (on this computer). A provider with no key yet says **needs a key**.
- **API Key** — paste the provider's key and press **Save key**. It is saved straight away, so that provider's models can be listed. The page says where to get one.
- **Chat Model** — the provider's own list of models. After changing provider, choose one of its models; **Save** stays off until a key is saved and a model is chosen, so Gerry is never left unable to answer.
- **Document Embeddings** — OpenAI, Gemini and Mistral have an embedding model as well as chat. Choose one of them and the embeddings are **set automatically** to the same provider, on the same key: there is nothing more to fill in (press **Change** to pick something else). Claude, Grok, DeepSeek, Groq and OpenRouter have no embedding model, so the embeddings stay with what you have (Voyage AI is recommended beside Claude).
- **If the Knowledge Base already has documents**, the embeddings are *not* moved for you, because every document would have to be re-indexed with the new model. The page offers **Use … for embeddings too**, says how many documents that affects, and **Keep …** undoes it before you save.
- **Re-index Now** — appears when the Knowledge Base was embedded with a different model than the one now chosen; re-embeds all Knowledge Base documents with live progress. Changing back before re-indexing clears it.
- **LLM ● / Embedding ●** — live API ping status indicators shown inline after saving
- **Only Claude reads scanned documents and images.** With another provider for chat, keep Claude for **Document Extraction** under Models per Task if you use that.
- The model button under the chat box shows a tab for each provider that has a key.

### Appearance
Switch between Light, Dark, or System theme. Set your local timezone.

### Writing Voice
Build, edit, upload or remove your personal writing voice profile so Gerry's drafts sound like you — see [Writing Voice](#optional--writing-voice-make-drafts-sound-like-you).

### System Health
Live status of PostgreSQL, the active LLM (with API ping), active embedding provider (with API ping), disk space, and whether a Knowledge Base re-index is needed.

### Backup & Restore
Save everything Little Gerry holds into a single file, and load it back on this or any other computer.

**Making a backup.** The section opens with a summary of what you have — conversations, tasks, documents, how much disk it all comes to. Click **Back up everything** and Little Gerry writes one `.lgbackup` file into `C:\Users\<you>\.pmi-agent\exports`. It contains your database, every document you have imported, chat attachments and generated files. On a large library this takes several minutes; leave the window open. Backups already on this computer are listed underneath, and you can delete old ones from there.

**What a backup does *not* contain.** Your API keys and your Google sign-in are deliberately left out. After restoring you sign back into Google Workspace and paste your keys into **Settings → AI Engine** again.

**Restoring.** Click **Choose a backup file…**, pick the `.lgbackup` file, and check the details Little Gerry reads back from it — when it was made, which version made it, how many documents it holds. Restoring **replaces everything currently in Little Gerry**, so read that screen before confirming. A copy of your current database is taken first, into the same exports folder, in case you picked the wrong file. When it finishes, close Little Gerry and open it again.

**Moving to a new computer.** Make a backup on the old machine, copy the file across, install Little Gerry on the new machine, and load the backup from the very first screen of the setup guide. Your documents are decrypted on the way out and re-encrypted with the new machine's own key on the way in, so they open normally — the encryption key itself never leaves the computer that made it. Little Gerry will tell you the backup came from elsewhere and remind you to reconnect Google and re-enter your keys.

**Uninstalling.** Uninstalling Little Gerry leaves all of this alone. The uninstaller asks whether you also want your data deleted, and the answer is **No** unless you change it. Reinstalling picks up exactly where you left off.

### Updates
Click **Check for Updates** to compare your build against the latest on GitHub. Click **Install Update** to pull the latest version and restart automatically.

### Google Integration
Connect or disconnect your Google account (see [Google Workspace](#google-workspace)).

### The hub
Connect this computer to the firm's shared server, or disconnect it (see [The Hub](#the-hub)).

---

## Updating Little Gerry

**Automatic (default):**
Every time you start Little Gerry it checks for a newer version and, if one is available, installs it for you and applies any database updates before the app opens — so you're always on the latest build without doing anything. The update runs as a background step, so the app will briefly close to swap files and then reopen on its own.

Before an update installs, Little Gerry checks that the file is signed by your company (Precisian Medical Instruments for PMI) — not just that it came from the right place. A file that fails that check is deleted, the splash screen says the update "couldn't be verified", and your current version starts as normal. If you see that message, tell your administrator.

If the Node.js on your computer is older than the version Little Gerry needs, the first launch after an update brings it current — on Windows that's one extra "allow changes" prompt, the same as for the update itself.

**In-app (on demand):**
Go to **Settings → Updates** → **Check for Updates** → **Install Update**

**Manual:**
Double-click **`Update Little Gerry.bat`** from the install folder

---

## Tips & Example Prompts

### Knowledge Base queries
```
What are the VACTOR suction pressure specifications?
Summarize the current 510(k) regulatory strategy
What ISO 14971 risk controls are documented for VACTOR?
Find all references to battery life in the engineering documents
```

### Drive & Gmail (requires Google connected)
```
Can you see my PMI share drive?
List the contents of the VACTOR regulatory folder
Search my emails for anything from the FDA in the last 30 days
Read the most recent investor update email
```

### Research
```
What portable suction devices have received FDA 510(k) clearance?
Summarize current emergency medicine suction market size
Research ISO 13485 audit requirements for small medical device companies
```

### Tasks & executive assistance
```
What are my open tasks this week?
Create a task to review the VACTOR IFU by end of month
Draft an email to the FDA regarding our 510(k) submission timeline
Generate a VACTOR risk assessment section for ISO 14971
```

### Meetings
```
[Paste a meeting transcript]
"Summarize this meeting and extract all action items"
```

---

*Little Gerry is an AI assistant. All regulatory content, emails, and official documents must be reviewed by qualified personnel before use. Little Gerry cannot take write actions without explicit human approval.*

*Built for Precisian Medical Instruments · VACTOR Program · June 2026*
