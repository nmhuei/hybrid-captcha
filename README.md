# Websec hybrid captcha group 5

**Project report** · [English (PDF)](docs/report.pdf) · [Tiếng Việt (PDF)](docs/report_vi.pdf)

<p align="center">
  <img src="docs/screenshots/demo.gif" width="800" alt="Hybrid CAPTCHA demo showing a missed placement, a successful retry, and sign-in">
</p>

<details>
<summary>View 6 more screenshots</summary>

| Easy | Hard |
|:---:|:---:|
| ![Easy slider puzzle](docs/screenshots/puzzle-easy.png) | ![Hard slider puzzle with two decoy cutouts](docs/screenshots/puzzle-hard.png) |
| **Incorrect placement** | **Successful sign-in** |
| ![Try again message after a misplaced piece](docs/screenshots/retry.png) | ![Welcome page after verification and sign-in](docs/screenshots/signed-in.png) |
| **Rate limit reached** | **Difficulty settings** |
| ![Sign-in form showing the remaining wait time](docs/screenshots/cooldown.png) | ![Admin panel with Hard mode saved](docs/screenshots/admin.png) |

</details>

## Installation

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
```

## Running the demo

```bash
# Terminal 1: API server
.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000

# Terminal 2: web client
.venv/bin/python client.py
```

Open the [sign-in page](http://localhost:3000) or the [admin panel](http://localhost:3000/admin).
