# Operations

This page is about running news-bot for real: what runs in production today, how a
new version gets there, where secrets live, how models and backups work, and what
the owner still has to do by hand.

For running the app on your own laptop, see [Getting started](../getting-started/README.md).
The exact deployment commands are in [`deployment/README.md`](../../deployment/README.md).
Hard words are explained in the [glossary](../glossary.md).

## What runs in production today

Production is the owner's **home-lab** laptop (12 GB of memory, an i5 processor). It
runs **Coolify** (a self-hosted tool that runs Docker apps), and a **Cloudflare
Tunnel** carries web traffic to it.

Coolify deploys the stack in
[`deployment/compose/coolify.compose.yml`](../../deployment/compose/coolify.compose.yml)
once its Git Source points at this repository (see
[the switch](#what-the-owner-still-has-to-do-by-hand)). Until 28 Nov it still read an
older copy in the `data-scientist-roadmap` repository, with only `mongo` and `api`;
roadmap D20 had wrongly recorded this repository as the source. The file has three
services:

| Service | Image | Memory limit | Notes |
| --- | --- | --- | --- |
| `mongo` | `mongo:7.0.48` | 3 GB | 2 GB cache. Every connection must use TLS. Port 27017 is open on the machine itself and on the home network |
| `classifier` | `ghcr.io/mhd-riaz/news-collector-classifier:latest` | 1.5 GB | Downloads its model on its first start; refuses any `bundle.joblib` except the approved one |
| `api` | `ghcr.io/mhd-riaz/news-bot:latest` | 512 MB | The collector. Production mode, API sign-in on, classifier on |

The roadmap records the collector and MongoDB as running there (requirements R8 and
R9). That is a record, not a check of today's health.

**Not deployed yet:** the ranker, the web server, the MCP program and the planned
automatic pipeline. So readers cannot use the hosted site yet.

**Reaching the production database.** Production uses MongoDB Atlas (MongoDB's
hosted cloud database) on the free M0 tier. Atlas accepts only TLS (encrypted)
connections. The home lab's public IP changes when the modem restarts, so the
**Network Access** list allows every address (`0.0.0.0/0`). A long random password
and a user limited to the `news` database protect it instead.
The home-lab MongoDB and its data were lost when the server's OS was reset in
Dec 2026.

## How a new version reaches production

1. A pull request to `main` runs CI ([`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)).
   It has one job per part: `collector`, `ml`, `server`, `frontend` and `deployment`.
   Then it builds four images: `news-bot`, `news-collector-classifier`,
   `news-recommender` and `news-bot-server`. The `ci-passed` job is the one check that
   `main` requires.
2. A run on `main` also publishes each image to GHCR (GitHub's image store) with a
   `sha-<first 7 letters of the commit>` tag.
3. The `release` job runs only on `main`, and only when the GitHub repository
   variable `DEPLOY_ENABLED` is `true`. It first checks the deploy secrets. Then it
   moves the `latest` tag of all four images to this commit, and asks Coolify to
   redeploy. Coolify must answer with a 2xx status.

**Status:** on 22 Nov 2026, `DEPLOY_ENABLED` was set to `false` until the first green
`main` run. `COOLIFY_WEBHOOK` was not yet a repository secret then (roadmap work log).
On 25 Dec 2026, release run 51811501077 asked Coolify to redeploy and Coolify
deployed that commit (HTTP 200). Coolify's API access (Settings → Advanced) must be
on, or every token gets 401. A local image build is not a deployment.

**Roll back** by setting `NEWS_IMAGE`, `NEWS_CLASSIFIER_IMAGE`, `NEWS_RECOMMENDER_IMAGE` and
`NEWS_SERVER_IMAGE` in Coolify to an earlier release's `sha-` tags, all from the same
commit, and redeploying. Unset them to follow `latest` again.

### Settings production needs

In **Coolify**, the compose file stops with an error if one of these is missing:

| Variable | What it is |
| --- | --- |
| `NEWS_AUTH_API_KEYS` | Keys for the collector API, comma-separated. Make one with `openssl rand -hex 32` |
| `NEWS_AUTH_BASIC_USERNAME`, `NEWS_AUTH_BASIC_PASSWORD` | A user name and a password of at least 16 characters |
| `NEWS_CLASSIFIER_API_KEY` | The key the collector and the classifier share. Make one with `openssl rand -hex 32` |
| `NEWS_MONGO_URI` | The Atlas connection string (`mongodb+srv://...`). Its user needs `readWrite` on the `news` database. Mark it secret; never print it |
| `NEWS_RECOMMENDER_API_KEY` | The key the web and the ranker share. Make one with `openssl rand -hex 32` |
| `NEWS_PUBLIC_URL` | The reader site's https address, e.g. `https://news.mxdio.com` |
| `NEWS_GOOGLE_CLIENT_ID`, `NEWS_GOOGLE_CLIENT_SECRET` | A Google Cloud OAuth client (Web application) whose redirect URI is `<NEWS_PUBLIC_URL>/auth/callback` |

Optional ones include `NEWS_IMAGE`, `NEWS_CLASSIFIER_IMAGE`, `NEWS_RECOMMENDER_IMAGE`, `NEWS_SERVER_IMAGE`,
`NEWS_RANKER_SNAPSHOT`, `NEWS_MONGO_DATABASE`, `NEWS_BOOTSTRAP_SOURCES_PATH` and
`NEWS_LOGGING_LEVEL`. Leave `NEWS_CLASSIFIER_MODEL_SHA256` unset: the compose file
already holds the approved model's checksum (see
[the classifier guide](../services/classifier.md#deploy-the-v4-classifier-d19)).

The ranker reads its snapshot from `/srv/news-bot/ranker-snapshots` on the server
(readable by uid 10001); copy one there once, as the compose file's ranker comment
shows. In Coolify, give `web` and `api` their domains (Configuration → General),
with `http://` because the Cloudflare Tunnel ends TLS.

In **GitHub**, the repository needs the secrets `COOLIFY_WEBHOOK` and
`COOLIFY_TOKEN`, plus `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET` if
Cloudflare Access protects Coolify.

## The home-lab move to Helm (planned)

The owner chose to move the home lab from Coolify to **k3s** (a small Kubernetes).
A **Helm** chart in `deployment/helm/news-bot` will run the app there, with one
settings file per environment (roadmap D21, task RS6). Docker Compose stays for
laptops.

**Status:** in progress. Nothing runs on k3s yet. Coolify stays until the switch.
The switch must not stop collection, and the article counts must match before and
after (project hard rule 1). Start at [`deployment/README.md`](../../deployment/README.md);
the chart's own steps, including moving the database from Coolify, are in
[`deployment/helm/news-bot/README.md`](../../deployment/helm/news-bot/README.md).

## Environment files and secrets

- Real settings files are `deployment/env/<environment>.env`: `local.env` for a laptop
  and `home.env` for the home server. **Git ignores them.** They hold passwords and
  keys.
- Only the templates are committed: `deployment/env/*.env.example`. Copy one, then
  fill in the values. [`deployment/env/README.md`](../../deployment/env/README.md)
  explains each file.
- Never print, paste or commit a real env file (project hard rule 6). Never put a
  secret in `configs/`, in code, or in a log.
- In production today, the secrets are typed into the Coolify web page; Coolify uses
  no file. The Helm chart will read them from one Kubernetes Secret made from
  `home.env`.
- To check which database a command will use without printing its address, run
  `make -C ml rec-inspect`.

### Database users

[`deployment/mongo/mongo-users.js`](../../deployment/mongo/mongo-users.js) creates one
MongoDB user per program: `collector`, `batch`, `ranker`, `reader`, `owner` and
`mcp`. Run it once as the MongoDB root user, with the passwords in the environment:

```bash
mongosh "$NEWS_MONGO_ROOT_URI" --quiet --file deployment/mongo/mongo-users.js
```

It needs `NEWS_MONGO_DATABASE` and six passwords:
`NEWS_MONGO_COLLECTOR_PASSWORD`, `NEWS_MONGO_BATCH_PASSWORD`,
`NEWS_MONGO_RANKER_PASSWORD`, `NEWS_MONGO_READER_PASSWORD`,
`NEWS_MONGO_OWNER_PASSWORD` and `NEWS_MONGO_MCP_PASSWORD`. Each must be 64 hex
characters (`openssl rand -hex 32`), and all must differ. You can run it again; it
updates the users. What each user may do is on the
[architecture page](../architecture/README.md#who-may-read-and-write).

**Status:** the owner confirmed on 26 Oct that production has its database users. The
`mcp` user was added to the script on 27 Nov. Whether production has it is not
recorded.

## Models

- Model files are not in git. [`ml/models.toml`](../../ml/models.toml) lists them with
  their SHA-256 checksums.
- They are in the project's public Google Drive folder (the link is in `ml/models.toml`).
  `make -C ml models` downloads them into `ml/models/` and checks them, with no sign-in.
  A backup copy of each one is a release in the private repository
  `mhd-riaz/news-bot-archive`.
- Production downloads the model the first time the classifier starts, into its
  `classifier-models` volume, and checks it. See
  [Deploy the V4 classifier](../services/classifier.md#deploy-the-v4-classifier-d19).
- Keep every old model's archive in Drive and its release, so a rollback needs no
  retraining.

## Backups

- **Decision (roadmap D2, 26 Oct):** database backups go to a disk or a NAS on the
  home network. Neither one protects against losing the whole site, for example to
  theft or fire.
- **Plan (roadmap C15):** a daily, encrypted `mongodump` to that disk, and a practice
  restore into a scratch database.
- **Status:** not set up yet (roadmap M1.8). No restore has been rehearsed.

The code itself is backed up: on 27 Nov 2026 the owner made a private copy of the
repository, `mhd-riaz/news-bot-archive`, and a copy on the laptop (roadmap RS0). Those
are not database backups.

## Health checks and alerts

- The compose files check each service: MongoDB with a `ping`, the classifier and the
  collector with `/health/ready`. The collector's check covers MongoDB only, not the
  classifier.
- Alerts are deferred to V2 (roadmap D3). Nothing sends the owner a message when
  something breaks.

## What the owner still has to do by hand

**First, switch Coolify to this repository.** Until 28 Nov it deployed an older copy
of the file from `data-scientist-roadmap`. In the app's settings:

1. **Git Source:** Repository `git@github.com:mhd-riaz/news-bot.git`, Branch `main`.
2. **General → Build & deploy:** Base directory `/deployment/compose`, Docker compose
   location `/coolify.compose.yml`. Update the description too.
3. **Environment Variables:** add `NEWS_CLASSIFIER_API_KEY` (the old copy had no
   classifier). If `NEWS_IMAGE` is set, it must be `ghcr.io/mhd-riaz/news-bot:latest`
   or empty.
4. Select **Reload compose**, save, then **Redeploy**. If Coolify cannot read the
   repository, give its deploy key read access to `news-bot`.

The database stays: the `mongo-data` volume name, the TLS setup, the ports and the
`collector` password are the same as in the old copy. The classifier downloads its V4
model by itself on its first start.

Each item links to its roadmap task.

1. **Google sign-in (D10).** Create a Google OAuth client of type "Web application".
   Its redirect address is `<NEWS_PUBLIC_URL>/auth/callback`; for the chosen
   hostname that is `https://news.mxdio.com/auth/callback`. Set
   `NEWS_GOOGLE_CLIENT_ID` and `NEWS_GOOGLE_CLIENT_SECRET` (RS4 waits for this).
2. **Invite readers (M3.9)** with `uv run newsbot-server readers invite <email>`.
3. **Turn on deployment (M0.5, now RS6).** Add the GitHub secrets above, then set
   `DEPLOY_ENABLED` to `true` when ready.
4. **Put the V4 classifier into production (ML4.7, now RS6).** Deploy; the classifier
   downloads the model by itself on its first start. Then relabel the old
   stories until the command reports `updated` as 0. The command is
   `make -C collector backfill-reclassify` with production settings, or the same
   program inside the production `api` container: `/app/backfill -reclassify`.
5. **Fill old articles (M1.5, now RS6).** After that deploy, run the C1 backfill until
   nothing is left: `make -C collector backfill` with production settings, or
   `/app/backfill` inside the `api` container. The roadmap plans to run it in the
   `api` container once the deploy is healthy.
6. **Add the `mcp` database user** in production before the MCP program is deployed.
7. **Set up k3s on the home lab (RS6)** and copy the database across, without stopping
   collection.
8. **Set up database backups (M1.8, D2)** and rehearse a restore.
9. **Arrange the human reading review (M0.2):** confirm the testers and their times.
10. **Decide the open questions** in [roadmap §7](../project/roadmap.md#7-open-decisions-owner),
    such as how long to keep reader data (D4) and the content and image rights (D6).

Commands that write to the production database must be chosen on purpose. Never run
them by accident from a laptop.
