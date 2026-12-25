# Start here

A one-page guide for people who want help with their own taxes. You do not need to
know how to program, but you need to be able to run a few commands.

## What it does

An AI agent on your computer reads your tax documents, works out your taxes with
tested code, and tells you what it found. Use it for three jobs:

| When | What you get |
|---|---|
| **October to December** | Your projected tax for the year, and moves that can lower it before December 31 |
| **January to April** | A check of the return that your tax software made, line by line |
| **Any time** | How much more to put into a 401(k), IRA or HSA, and what a Roth conversion costs |

**It does not file your return.** File with tax software such as FreeTaxUSA or
TurboTax, or with a tax professional. This is a second pair of eyes, not tax advice.

## Does it fit you?

It is built first for people in **California** with pay from a job (W-2), 1099 income,
investments, stock from an employer, a 401(k) or IRA, and common deductions.

It stops, and names the form, when it cannot work something out: health insurance from
a marketplace, many rentals, a move to another state. That is on purpose. A stop means
"use your software or a professional for this part". See [Who this fits](WHO-IT-FITS.md).

The California return is ready for tax year **2025**. For 2026, the year-end plan works
now; the return check waits until the state publishes its 2026 forms.

## Before you start: your privacy

- Your files stay on your computer. The toolkit never uploads them.
- **Your AI agent is different.** It sends what it reads, including your tax documents,
  to the company that runs it. Read that company's privacy settings and turn off
  training on your data.
- Run it only on your own computer, never in a cloud or background agent.
- Never put your documents, or this folder after you have used it, on GitHub.
- It keeps only the last four digits of a Social Security number.

## Install

You need Python 3.13 or newer, Git, and one AI agent: Claude Code, Codex, Cursor,
Kimi Code or GitHub Copilot. The agent needs live web search, because it looks up each
year's tax figures.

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
2. `/tax-project 2026`: your tax for the whole year. Have your latest pay stub and last
   year's return ready. Ask it to save the projection for year-end planning.
3. `/tax-harvest`: which losing investments are worth selling. Export your lots
   ("unrealized gain/loss by lot") from your broker first.
4. `/tax-roth-convert`: what it costs to move money from an IRA to a Roth IRA now.
5. `/tax-retirement`: how much room is left in your 401(k), IRA and HSA.

Say that you do not have a finished return yet: steps 3 and 4 then start from the
projection of step 2. They need two facts from you: the unused investment loss on last
year's return, and the year's Social Security benefits. With benefits, or with the
alternative minimum tax (for example, after buying shares with incentive stock options),
they stop.

**When your tax forms arrive**

1. Put the forms in `documents/`: W-2, 1099, 1098, broker statements, and last year's
   return.
2. `/tax-setup 2026`, if you have not done it for that year. Then `/tax-parse`: reads them.
3. `/tax-compute`: works out the return.
4. Prepare the return in your tax software and save its PDF, but do not file yet.
5. `/tax-verify`: compares the two, line by line.
6. `/tax-review`: looks for mistakes and missed deductions.

When the two do not agree, find out why before you file. Either one can be wrong.

## Read the answer carefully

- **A stop is an answer.** Do not tell the agent to go around it.
- **Read the warnings.** They say what is not counted, and if the figure can be too
  high or too low.
- **Check before you act.** Before you sell, convert or pay a large amount, compare the
  figure with your tax software or ask a professional.
