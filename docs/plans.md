# Paths: opportunities as tools

Most opportunities are not ends in themselves: a summer school makes a fellowship application stronger, a competition
result opens an internship interview, a fellowship pays for the master's. Scout treats them as **steps towards a goal**
and suggests **paths**: a real opportunity for each step, in deadline order, that you can follow.

## Playbooks

A playbook says how a kind of goal is usually reached. It is a short YAML file in `config/playbooks/` (or your own in
`personal/playbooks/`, which replaces the shared one of the same name):

```yaml
# config/playbooks/funded-masters.yaml
title: A funded master's abroad
steps:
  - id: build
    title: A summer school or research stay in the field
    kinds: [summer_school, research]
    window: [-24, -10]          # its deadline falls 24 to 10 months before the goal's date
  - id: signal
    title: A competition result or a fellowship that shows ability
    kinds: [competition, research]
    window: [-18, -8]
    optional: true              # a path may leave it out
  - id: fund
    title: The scholarship that pays for it
    kinds: [scholarship]
    window: [-14, -3]
    effort: 3                   # three times the work of an ordinary application
```

A step may also name `topics` it must be about. Scout ships four: `funded-masters`, `internship`, `research-career` and
`exchange-semester`. Write your own for the plans you have; the knowledge of what leads to what is yours, and no data set
holds it.

## Goals with paths

A goal gets paths when it names a playbook and has a date (in the profile, or on the page's Profile screen):

```yaml
goals:
  - id: funded-masters
    title: A fully funded master's abroad from autumn 2028
    kinds: [scholarship]
    target_date: 2028-09-01
    playbook: funded-masters
```

## How a path is found

The planner (`beam` by default; `planner:` in `pipeline.yaml` picks another) works through the steps in order. Each step
takes an opportunity from the profile's feeds that is of the step's kind, has a deadline inside the step's window and not
before the previous step's, and is still open. It keeps the best few partial paths at each step, scores a path by its items'
scores (with a bonus for items serving the goal, and penalties for gaps and left-out steps), and offers the best two or
three that differ from each other. A step nothing fits yet shows as a gap: Scout keeps looking.

## Following a path

Choose one on the **Paths** screen (or `POST /profiles/{profile}/paths/{goal}/follow`). From then on the path is kept,
and checked each time you look: when one of its items closes, is dismissed or rejects you, the path is **replanned**
around it, keeping every step you saved or applied to, and the screen says what changed and why. Paths are plain search
over real opportunities and rules you can read; nothing invents a step.

| To | Do |
|---|---|
| See the paths | the page's **Paths** screen, or `GET /profiles/{profile}/paths` |
| Follow one | **Follow this path**, or `POST /profiles/{profile}/paths/{goal}/follow` |
| Stop | **Stop following this path**, or `POST /plans/{id}/abandon` |
| Check playbooks | `scout check` validates every playbook and every goal's `playbook:` |
