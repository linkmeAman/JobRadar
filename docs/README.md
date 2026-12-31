# Job Radar documentation

This directory is the detailed reference for the current Job Radar
implementation. The root `README.md` says what Job Radar is and how to set it
up; these documents explain the details behind it.

## Documentation map

- [Full guide](guide.md): every feature, command, and way to run Job Radar.
- [Knowledge base](knowledge-base/README.md): application systems, form
  questions, and a method for researching your own country and role.
- [Dashboard photos](screens.md): the main pages, phone views, and demo setup.
- [Developer notes](developer-notes.md): start here before changing code:
  decisions with evidence, known blocked sources, traps, and the backlog.
- [Market research and next steps](market-research.md): what raises interview
  rates, how other tools work, and what to build next.
- [Architecture](architecture.md): components, run sequence, state transitions,
  and failure boundaries.
- [Configuration](configuration.md): every YAML section, environment override,
  default, and precedence rule.
- [Sources](sources.md): JobSpy, public-source, ATS, and discovery adapters and
  their common output contract.
- [Database](database.md): tables, identity, migrations, WAL behavior, backups,
  retention, and recovery.
- [Web API](web-api.md): endpoints, authentication, request bodies, responses,
  and rate limits.
- [Automatic applications](auto-apply.md): Greenhouse submission, saved answers,
  the on/off switch, limits, confirmation, and stop conditions.
- [Question matcher](../tools/question_matcher/README.md): the optional small
  local model behind answer suggestions, and how to install or retrain it.
- [Operations](operations.md): installation, scheduling, monitoring, backup,
  recovery, and troubleshooting runbook.
- [macOS services](macos-services.md): quick reference for restarting,
  checking, and troubleshooting the three LaunchAgents.
- [Development](development.md): test workflow, extension points, and change
  checklist.
- [Documentation change log](documentation-changelog.md): documentation audit,
  corrections, validation status, and maintenance checklist.
- [Security](../SECURITY.md): secrets, private data, UI exposure, and incident
  response.
- [Security audit](security-audit.md): dated vulnerability review of the
  scraping pipeline, web UI, and deployment surface with fix status.

## Source of truth

When documentation and implementation disagree, use this order while fixing
the discrepancy:

1. Executed code and deployment units.
2. Tests that exercise the behavior.
3. `config.yaml`, `.env.example`, and container manifests.
4. Detailed documents in this directory.
5. Summary prose in `README.md` and `PROJECT.md`.

Document any intentional behavior change in the same commit as the code.
