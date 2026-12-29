# Start here

A one-page guide for people who want help with their own taxes. You do not need to
know how to program, but you need to be able to run a few commands.

## What it does

An AI agent on your computer reads your tax documents, works out your taxes with
tested code, and tells you what it found. Use it for three jobs:

| When | What you get |
|---|---|
| **October to December** | Your projected tax for the year, and moves that can lower it before December 31 |
| **January to April** | A check of the return that your tax software made, before you file it |
| **Any time** | How much more to put into a 401(k), IRA or HSA, and what a Roth conversion costs |

**It does not file your return.** File with tax software such as FreeTaxUSA or
TurboTax, or with a tax professional. This is a second pair of eyes, not tax advice.

## Does it fit you?

It is built first for people in **California** with pay from a job (W-2), 1099 income,
investments, stock from an employer, a 401(k) or IRA, and common deductions.

It stops, and names the form, when it cannot work something out: health insurance from
a marketplace, many rentals, a move to another state. That is on purpose. A stop means
"use your software or a professional for this part". See [Who this fits](WHO-IT-FITS.md).

For 2026, the year-end plan works now. The check of a 2026 California return can start when the
state has published its 2026 figures, early in 2027. Working out a whole California return here is
ready for tax year **2025** only.

## Before you start: your privacy

- Your files stay on your computer. The toolkit never uploads them.
- **Your AI agent is different.** It sends what it reads, including your tax documents,
  to the company that runs it. Read that company's privacy settings and turn off
  training on your data.
- Run it only on your own computer, never in a cloud or background agent.
- Never put your documents, or this folder after you have used it, on GitHub.
- It keeps only the last four digits of a Social Security number, and its own reader hides
  the rest before the agent sees the page. **An agent must open each document with that reader:**
  `sh agents/lib/run.sh agents/lib/parse_utils.py extract 'FILE'`. Another way of opening it
  shows the whole number. In Claude Code, the usual other ways are blocked when you start it in this folder.

## Install

You need Python 3.13 or newer, Git, and one AI agent: Claude Code, Codex, Cursor,
Kimi Code or GitHub Copilot. The agent needs **live** web search, because it looks up each
year's tax figures, and an old figure gives a wrong result that looks right. **With Codex,
put `web_search = "live"` in `~/.codex/config.toml` first**: its search uses saved pages by
default. For other agents, see [Agent compatibility](contributing/agents-compat.md).

```bash
git clone https://github.com/yarikmsu/tax-prep-skills.git
cd tax-prep-skills
python3 -m venv .venv &&
  sh agents/lib/run.sh -m pip install -r requirements.txt
bash agents/install.sh --hooks-only
```

Then open your agent in this folder. To try it first with made-up numbers, use the
[Quickstart](QUICKSTART.md).

## What to type

Type these to your agent, one at a time, and answer its questions. If it does not know
the name, write "follow `.agents/skills/tax-setup/SKILL.md`" with the right name.

**Before December 31**

1. `/tax-setup 2026`: answers about you, and the year's tax figures. **Write the year.**
   Without it, the command takes last year.
2. `/tax-project 2026`: your tax for the whole year. Put your latest pay stub in `documents/`
   and last year's return in `documents/prior_return/` first. Ask it to save the projection for year-end planning.
3. `/tax-harvest`: which losing investments are worth selling. Export your lots
   ("unrealized gain/loss by lot") from your broker first.
4. `/tax-roth-convert`: what it costs to move money from an IRA to a Roth IRA now. Skip it without a traditional IRA.
5. `/tax-retirement`: how much room is left in your 401(k), IRA and HSA.
6. `/tax-scenario`, and ask for the one page of year-end moves: what each move saves or
   costs, what all of them do together, and the last day for each one. Under it stands what to choose
   for January: day care money at work, the 401(k) rate and the W-4. **The sign-up at work can end before
   December 31.**

Say that you do not have a finished return yet: steps 3, 4 and 6 then start from
the projection of step 2. They need two facts from you: the unused investment loss on last
year's return, and the year's Social Security benefits. With benefits, they stop.

**The alternative minimum tax is left out** unless you give a Form 6251 worksheet for the year that
a tax professional has reviewed. The report then says "AMT NOT MODELED", and it does not stop. If you bought
shares with incentive stock options and kept them, the real tax can be much higher: ask a
professional before you act on these figures. **If those shares have fallen since you bought them this
year, ask before December 31.** Selling some of them this year can lower the tax a lot, and in January it
is too late.

**When your tax forms arrive**

1. `/tax-setup 2026`, if you have not done it for that year. Write the year of the forms:
   the year in which you earned the money, not the year in which you file. It makes a private
   `documents/` folder and tells you where. Say that you only want your software's return checked: it then asks fewer questions.
2. If you have last year's return as a PDF, ask the agent to make `documents/prior_return/`
   and put it there. Then `/tax-rollover 2025`: brings in its unused losses and credits. It
   shows you each figure that it read, and uses them only after you confirm them.
3. Put the forms in `documents/`: W-2, 1099, 1098 and broker statements. **Use the PDF from the
   payroll, bank or broker website, not a photo or a scan.** The toolkit cannot read a picture.
4. Prepare the return in your tax software and save its PDF, with all forms and schedules, but do not file yet. Save it
   in the folder that holds `documents/`, next to it and **not inside** it.
5. `/tax-verify <name of that PDF>`: a fresh agent works your return out from the documents and
   names each line of the software's return that is wrong, and why. It takes about a minute.
   It checks the federal and the California return, and says what it did not check.

**If you want more,** the toolkit can also work out the whole return itself: `/tax-parse`,
`/tax-compute`, then `/tax-review`, which looks for missed deductions too. For a California
return this needs the state's forms of that year in the toolkit. The first two take longer and cost more.

When the two do not agree, find out why before you file. Either one can be wrong.

## Read the answer carefully

- **A stop is an answer.** Do not tell the agent to go around it.
- **Read the warnings.** They say what is not counted, and if the figure can be too
  high or too low.
- **Check before you act.** Before you sell, convert or pay a large amount, compare the
  figure with your tax software or ask a professional.
