# Pull Request

## What this changes

<!-- One or two sentences. The "why" matters more than the "what" — the diff
shows the what. Link related issues. -->

## How I tested it

<!-- Be specific. "Ran `pytest`" is fine. "Ran the Whitfield seed and verified
the Contradictions tab shows three real cards" is better. Include screenshots
for UI changes. -->

## Checklist

- [ ] `pytest` is green on this branch.
- [ ] `npm run build` is green on this branch.
- [ ] If I changed schema: a new Alembic revision exists and both `upgrade`
      and `downgrade` succeed on Postgres.
- [ ] If I changed an API contract: the OpenAPI schema renders without
      errors and the matching TS type in `frontend/src/types/index.ts` is
      updated.
- [ ] I added an entry to `CHANGELOG.md` under "Unreleased" if the change is
      user-visible.
- [ ] If I added a new env var: it's in `backend/.env.example` AND
      `DEPLOYMENT.md`.
- [ ] No `.env`, `*.db`, or credentials are committed.
- [ ] AI-generated code in this PR has been reviewed and tested by me.

## Responsible-AI (only for AI-touching changes)

- [ ] Every AI claim in this PR is citation-anchored.
- [ ] No status auto-promotion from `AI_SUGGESTED` to `CONFIRMED` was added.
- [ ] Attorney-review disclaimer is present on any new AI output surface.
