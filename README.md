# Hearthpage

Talk to an [opencode](https://opencode.ai) agent from your browser; it answers by rewriting the web page you're looking at.

## Setup

Needs Python 3.12+, [opencode](https://opencode.ai) V2 and [esbuild](https://esbuild.github.io) on your PATH.

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp env.example .env   # add your OpenRouter key
```

For development, install the dev requirements and the git hook:

```sh
.venv/bin/pip install -r requirements-dev.txt && .venv/bin/pre-commit install
```

## Run

```sh
.venv/bin/python server.py
```

Open http://localhost:29110. The mic needs HTTPS or localhost, so from another machine use `ssh -L 29110:localhost:29110 <server>`.
