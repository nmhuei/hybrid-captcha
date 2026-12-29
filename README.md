# Websec hybrid captcha group 5

**Project report** · [EN (PDF)](docs/report.pdf) · [VI (PDF)](docs/report_vi.pdf)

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

Requires Python 3.12.

```bash
git clone https://github.com/nmhuei/hybrid-captcha
cd hybrid-captcha
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
```

Set these values in `.env`:

```bash
ADMIN_PIN=your-pin
SESSION_SECRET=a-long-random-string
ADMIN_SESSION_SECRET=another-long-random-string
```

On Windows, use `py -3.12 -m venv .venv`, `.venv\Scripts\python`, and `copy` instead.

## Running the demo

```bash
# Terminal 1: API server
.venv/bin/python server.py

# Terminal 2: web client
.venv/bin/python client.py
```

Open the [sign-in page](http://localhost:3000) or the [admin panel](http://localhost:3000/admin).
