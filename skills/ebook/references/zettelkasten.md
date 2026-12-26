# Zettelkasten methodology — practical guide

A working synthesis of Sönke Ahrens's _How to Take Smart Notes_ (Luhmann's
Zettelkasten method) and Tiago Forte's _Building a Second Brain_ (CODE/PARA),
written to be **actionable** for an agent supporting a personal knowledge
workflow. Source quotes appear at the end.

## Two methodologies, side by side

| Aspect           | Ahrens / Zettelkasten                  | Forte / Second Brain                             |
| ---------------- | -------------------------------------- | ------------------------------------------------ |
| Primary goal     | Think — generate emergent insight      | Ship — deliver output, projects, expression      |
| Organization     | Bottom-up via links; no topic folders  | Top-down by actionability: **PARA**              |
| Note granularity | Atomic: one idea per note              | Atomic, but "Intermediate Packets" can be larger |
| Distillation     | Translate into own words while reading | **Progressive Summarization** (4 layers)         |
| Connection model | Dense note-to-note links, index notes  | Search + browse + tags + serendipity             |
| Selection rule   | Relevant to your own thinking          | "Keep what resonates"                            |
| End state        | Slip-box that "talks back" to you      | Library of reusable building blocks              |

They are **complementary, not competing**. Use Ahrens's pipeline for capture
and idea development; borrow PARA when active projects need a folder skin;
use Progressive Summarization on literature notes to make them re-findable.

## The combined workflow this skill supports

### 1. Capture (fleeting notes)

Anything that catches your attention: scratch notes, voice memos, photos,
highlights. Inbox-only. Process daily.

**Rule (Forte's "Capture Criteria"):** keep if it's inspiring, useful,
personal, or surprising. Discard the rest.

**Rule (Ahrens):** if you already know exactly what you want to say, skip
fleeting and go straight to permanent.

### 2. Read & write literature notes

While reading: write down what you don't want to forget, in _your own words_,
extremely briefly. Quotes are dangerous — they let you skip understanding.

Each literature note carries: short content note + full bibliographic source.
Optional: apply **Progressive Summarization** layers (bold key passages, then
highlight, then optional executive summary) so the note stays usable later.

Use `ebook` commands to support this step:

```bash
ebook meta book.epub                          # citation info
ebook cite book.epub                          # one-line ready-to-paste
ebook toc book.epub                           # orient yourself
ebook section book.epub 'chapter title'       # read targeted passage
ebook search book.epub -i -C 3 'concept'      # find quotes around a theme
```

### 3. Write permanent notes (the actual Zettelkasten)

For each idea worth keeping, write **one note, one idea**, in full sentences,
as if for someone else. The crucial step: _think about how this note relates
to what is already in your slip-box_.

Ask, while writing:

- Does it contradict, correct, support, or extend an existing note?
- Can it combine with others to generate something new?
- What questions does it raise?

Use the [permanent-note template](../templates/permanent-note.md).

Then **add it to the slip-box** by:

1. Filing it behind the most directly related note (in a digital tool: link).
2. Adding outgoing links to other related notes (these are the high-value moves — they create the network).
3. Ensuring it's findable: link from your index, or from a structure note that is itself indexed.

Throw away the fleeting note. File the literature note in your reference
system. Only the permanent note matters now.

### 4. Build structure notes ("entry-point notes")

When a topic has grown to ~10+ permanent notes, write a **structure note**:
a curated, ordered set of links to the relevant permanent notes with
one-sentence pointers. Luhmann had up to 25 links per entry note.

This is the bottom-up alternative to top-down folders. Structure notes
emerge from existing material, not from a pre-imposed taxonomy.

Use the [structure-note template](../templates/structure-note.md).

### 5. Develop and write (project phase)

Don't pick a topic and _then_ read for it. Pick a topic from what has
**already accumulated** in your slip-box. Notes with the densest clusters
tell you where your real interests are.

To produce output: collect relevant permanent notes onto a "desktop",
arrange them, find the holes, draft. Each draft is itself an Intermediate
Packet (Forte) — save it for reuse in later projects.

## PARA as an optional second skin

PARA organizes by **actionability**, not topic:

- **Projects** — short-term, has end date, clear deliverable
- **Areas** — long-term standards (Health, Finances, a job role)
- **Resources** — topics of interest, reference material
- **Archives** — inactive items from above

If you do project work, layer PARA over your reference/literature notes
**but not over the slip-box itself**. The slip-box stays flat and linked;
PARA gives you a workspace for what's hot right now.

Rule of thumb: _most actionable_ lives in Projects; _least actionable but
still alive_ lives in Resources. Move things between buckets freely.

## Intermediate Packets (IPs)

From Forte. Reusable mid-sized work units:

- Distilled notes (a book chapter summarized in your own words)
- Outtakes (cut paragraphs)
- Work-in-process (drafts, plans, slides)
- Final deliverables
- Documents created by others (with attribution)

An IP is the unit between an atomic permanent note and a finished project.
Save them. The next project starts with assembly, not a blank page.

## Three foundational principles to remember

1. **Write everything down.** "We need a reliable and simple external structure to think in that compensates for the limitations of our brains." — Ahrens
2. **Connect, don't collect.** A note in isolation is worthless. The value is in the _network_ it forms with others.
3. **Ship.** "Information becomes knowledge — personal, embodied, verified — only when we put it to use." — Forte

## When the two systems disagree

| Question                               | Ahrens says                                  | Forte says                                                 |
| -------------------------------------- | -------------------------------------------- | ---------------------------------------------------------- |
| Top-down folders?                      | No. They constrain emergence.                | Yes, but only PARA (action-shaped, not topic-shaped).      |
| Highlight in source material?          | Suspicious — it lets you skip understanding. | Yes, then progressively distill the highlights.            |
| What's the goal of note-taking?        | Develop original thinking.                   | Produce output and ship projects.                          |
| How important is the slip-box network? | Central. It _is_ the system.                 | Less so — search + tags + browsing + serendipity carry it. |

**Default to Ahrens** for the long-term knowledge layer (permanent notes,
linking). **Borrow Forte** for the action layer (project folders, capture
criteria, progressive summarization on literature notes, IP reuse).

## Quoted sources

> "The slip-box became his dialogue partner, main idea generator and productivity engine. […] But he collected his notes in his slip-box in such a way that the collection became much more than the sum of its parts."
> — Ahrens, _Smart Notes_, §1.2

> "He did not just copy ideas or quotes from the texts he read, but made a transition from one context to another. It was very much like a translation where you use different words that fit a different context, but strive to keep the original meaning as truthfully as possible."
> — Ahrens, §1.3

> "The numbers bore no meaning and were only there to identify each note permanently. […] He did not organise his notes by topic, but in the rather abstract way of giving them fixed numbers."
> — Ahrens, §1.3

> "Make fleeting notes. […] Make literature notes. […] Make permanent notes. […] Add your new permanent notes to the slip-box."
> — Ahrens, §2.1 (the four-step pipeline)

> "Keep only what resonates in a trusted place that you control, and to leave the rest aside."
> — Forte, _Building a Second Brain_ (Capture)

> "The best way to organize your notes is to organize for action, according to the active projects you are working on right now."
> — Forte (Organize)

> "Every idea has an 'essence': the heart and soul of what it is trying to communicate. […] Highlight the main points of a note, and then highlight the main points of those highlights, and so on, distilling the essence of a note in several 'layers.'"
> — Forte (Distill / Progressive Summarization)

> "Intermediate Packets are the concrete, individual building blocks that make up your work. […] Like LEGO blocks, the more pieces you have, the easier it is to build something interesting."
> — Forte (Express / IPs)
