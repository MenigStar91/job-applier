# Job applier

## Architecture

The profile is versioned JSON. The attached November 2026 resume is the authority for recent employment, education, and featured projects. The existing portfolio supplies archived projects, campus activities, and community links. Keep dates at their source precision. Resolve discrepancies manually when importing new data.

| Layer | Initial stack | Trade-off |
| --- | --- | --- |
| Profile | JSON in Git, with a Git-ignored local application profile | Easy to edit and diff. Plan a schema and validation when extending the form data. |
| Profile API | FastAPI and OpenAPI on localhost | The CLI and browser runner share one data contract. The public site can load its own build-time copy. |
| Portfolio | Python-generated static site on GitHub Pages | No backend hosting bill. Profile changes require rebuilding the site. |
| Job ingestion and queue | Python adapters and SQLite with a single writer | Durable state on one machine. A shared database and queue make sense when independent workers need to share state. |
| Scheduling and forms | Local cron or launchd for ingestion and Playwright for supported forms | A local runner owns its application session. Scheduled work needs an awake machine. A Chrome extension can add an interactive form review surface later. |

## Profile API

| Endpoint | Response |
| --- | --- |
| GET /api/v1/profile | Complete public profile |
| GET /api/v1/profile/{category} | Identity, summary, skills, experience, education, projects, openSource, or archive |
| GET /api/v1/application-profile | Public profile plus local contact, education details, and application answers |
| GET /docs | Interactive API documentation |

The final public portfolio publishes its profile at https://menigstar91.github.io/api/profile.json. Copy it locally when refreshing the job applier profile. Keep the job applier repository private.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
mkdir -p .private
curl -fsSL https://menigstar91.github.io/api/profile.json -o .private/profile.json
cp -n data/application-profile.example.json .private/application-profile.json
cp -n data/job-preferences.example.json .private/job-preferences.json
export PROFILE_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m uvicorn api.main:app --host 127.0.0.1
```

The application route requires an Authorization bearer header. Keep it on localhost. Keep the resume PDF, personal contact details, preferences, account settings, and browser state in .private or the operating system credential store as appropriate. Leave unknown application answers null until you confirm them. Publish only the public data and the static site build.

## Build order

1. **Profile foundation.** Curate the canonical profile from the resume and existing site. Verify the category endpoints and protected application profile locally.
2. **Portfolio.** Lead with backend engineering and IIT Jodhpur. Show the Arcesium experience, FiFi, and Trajectory Monitoring above the project archive. Use native View Transitions between project cards and detail pages, a lightly animated experience timeline, normal links, and reduced-motion support. Test mobile, keyboard navigation, and the production Pages build before deployment.
3. **Job discovery and ranking.** Populate the independent source registry with a company, connector type, board ID or URL, and collection cadence per entry. Start with Greenhouse, Lever, and Ashby published feeds and direct career pages with supported interfaces. Import job alert links or pasted URLs for boards where direct collection is unavailable. Fetch all available pages per configured source, save checkpoints, and record source errors. Retain provider requisition IDs, posting URLs, posted dates, raw descriptions, and normalized job fields. Deduplicate using canonical application links and requisition IDs.
4. **Matching.** Extract responsibilities, required versus preferred experience, seniority signals, location, and offer components. Rank by work and qualifications. Company-specific aliases such as SDE II, MTS, and LTMS are hints with provenance, with the description taking priority. Record evidence for each decision. Route missing compensation or ambiguous seniority to review. Use an evaluated rules baseline before adding optional local semantic models.
5. **Applications.** Build fixtures and adapters for supported employer forms first. Map fields to the application profile, then verify control values and uploads before submission. Send unknown answers, sign-in challenges, and attestations to review. Use a single submission record per requisition. Persist the submission attempt before sending and reconcile ambiguous results before retrying. Store confirmation IDs or timestamps. Enable unattended submission per supported provider only once its rules, confirmations, and duplicate handling are verified. Workday tenants require individual verification. Keep LinkedIn Easy Apply and Indeed Apply in the manual workflow unless an official integration authorizes automation.
6. **Scheduling and deployment.** Add CLI commands for fetch, rank, review, and application execution. Schedule fetch and rank separately from submission. Add bounded concurrency per source, backoff, and history exports before introducing multiple workers.

The source registry starts with verified public feeds for Stripe, Palantir, and OpenAI. Listing coverage depends on the sources configured and the access each exposes.

## Discover jobs

Set `data/job-sources.json` to include your selected ATS boards. Each source
has a `company`, `provider` (`greenhouse`, `lever`, or `ashby`), and `board`
(the provider's public board identifier). Then run:

```bash
python -m jobs.discover
```

The command fetches published jobs, stores source IDs and descriptions in
`.private/jobs.sqlite3`, and emits candidate jobs as JSON Lines with match
evidence. Multiple sources run concurrently, and a failed source does not
discard successful fetches. An unsuccessful source makes the command exit
nonzero so a scheduled run can report failures. The initial ranker flags title,
location, experience, and compensation uncertainty for review. It does not
submit applications or claim to verify compensation from the feeds.

## Tailor a resume for a posting

After discovery, use the posting ID emitted in the review output:

```bash
python -m jobs.resume 'provider:board:posting-id' --output .private/resumes/role.pdf
```

The generator ranks existing skills, experience highlights, and projects from
the shared JSON against the posting. It keeps employers, dates, titles, and
claims from the source data. The PDF is text-selectable. Check the selected
projects in the command output. Future submission adapters can call the same
renderer with the selected posting and use the generated PDF as the attachment.

## Review and prepare applications

```bash
python -m jobs.discover
python -m jobs.review list --limit 15
python -m jobs.review prepare 'provider:board:posting-id'
python -m jobs.review dismiss 'provider:board:posting-id'
```

The shortlist ranks stored postings using your local preferences and shows the
location, employer URL, last-seen timestamp, and match evidence. Confirm that
the posting is open and that the role and compensation meet your requirements.
Preparing a posting creates its tailored PDF under `.private/applications/`
and prints the PDF path and employer link. Prepared and dismissed postings
leave the shortlist. Re-running discovery preserves these decisions. Preparation
is local and does not contact the employer or submit an application.

For agent-assisted search, application materials, referrals, and interview prep, see the [job search playbook](docs/job-search-playbook.md).

## Employer form integration test

Install a browser and run the loopback test:

```bash
python -m playwright install chromium
python -m unittest discover -s tests -v
```

The test uses Oracle requisition 349043 as its scenario, a synthetic candidate,
and a locally hosted application form. It renders a tailored PDF, maps
the fields, attaches the PDF, submits to the mock server, and verifies that
the response identifies the same posting. Set `CHROMIUM_PATH` to use an
existing Chromium executable.

The reusable browser functions accept a verified origin and explicit field
labels. A live provider still needs a verified form mapping and a receipt
extractor matching that provider's confirmation screen. The loopback test
does not represent Oracle's production form or submit to Oracle.


### FreeHire discovery

The registry includes a keyless public FreeHire search for backend roles in
India. Edit its `filters` in `data/job-sources.json` to change the search
or add more role searches. Filters follow the [FreeHire API reference](https://freehire.me/docs/api).
Each configured search fetches one bounded page. Overlapping FreeHire queries
share stable posting IDs. The existing shortlist and PDF preparation work
with those IDs. The request sends search filters only, and outbound
application links may lead to employer sites.

### Discover, tailor, fill, and submit a mapped application

Start with `data/employer-form.example.json` and save a posting-specific mapping
under `.private/`. Use the exact stored posting URL, verified employer form URL,
and visible labels. Put private answers only in the local mapping or application
profile. Install Chromium with `python -m playwright install chromium`.

```bash
python -m jobs.apply '<job-id>' --mapping .private/employer-form.json --refresh
```

Use `--refresh` to fetch jobs first, or omit it to use the saved catalogue. If no tailored PDF has been prepared, the command generates it from the local profile before opening the browser. The browser fills mapped text and dropdown fields and attaches the PDF directly to the file input. Review
screening questions and submit in Chromium when ready. For a fully verified
mapping, add `--submit` to send this one application and record its receipt.
That mode requires the expected receipt URL, a visible confirmation selector,
and a receipt element whose `data-job-id` matches the employer requisition.
An interrupted send leaves a pending attempt in SQLite. Check the employer
before retrying. Manual submissions are not recorded automatically.

The sample mapping is illustrative. Live provider mappings must be verified
against their actual form and confirmation page. Sign-in gates, attestations,
and unmapped required fields may require manual completion.

For an embedded application provide both `frame_selector` and the exact HTTPS
`frame_url`. Use `resume_selector` for a hidden file input attached through
a custom upload button. Map dropdowns in `choices` using their accessible
labels. Supply the actual option text as the answer when the site uses
something more specific than Yes or No. Screening answers, CAPTCHA, sign-in,
consent, and receipt formats vary by employer. Verify each mapping before
using `--submit`.

### Run the recent-posting workflow

```bash
cp .env.example .env
python -m jobs.run_workflow --hours 48
python -m jobs.run_workflow --job-id '<job-id>' --mapping .private/employer-form.json --no-ai
```

The runner refreshes the configured sources and uses the publication timestamps
of ranked matches from that refresh. Listings with missing timestamps or only
an update timestamp remain available through the regular discovery and review
commands. A selected job must appear in the current window. The existing
application command prepares the PDF and opens Chromium for review by default.
Use `--submit` with a locally approved mapping and verified receipt rules.

For a verified login page, a local mapping may include an `auth` object with
`portal`, `url`, `username_label`, and `password_label`. The runner reads a
complete credential pair from `JOB_PORTAL_<PORTAL>_USER` and
`JOB_PORTAL_<PORTAL>_PASS`, the optional OS keyring
(service `job-applier:<portal>`), or the configured default pair. Finish sign-in
and any verification in Chromium. Put local settings in `.env` as
`KEY=value` assignments. Exported environment variables take precedence.

For optional screening drafts, add `unmapped_questions` to the local mapping
as an object keyed by existing text field keys. Set each value to the exact
question, and provide `ai_facts` as a short list of facts approved for sending
to the configured model provider. Local mapped and profile answers take
precedence. Drafts are cached per posting, question, facts, and model in the
local SQLite database. Review drafts in Chromium and copy approved wording
into the mapping's `answers` before using `--submit`. Use `--no-ai` to disable
both drafting and reuse of generated drafts.
