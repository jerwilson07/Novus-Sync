# WOM Role Sync Discord Bot

The WOM Role Sync Discord Bot is a Python-based application that automatically synchronizes roles between a [Wise Old Man (WOM)](https://wiseoldman.net/) group and a Discord server. This allows Old School RuneScape clans to manage their Discord roles based on their members' in-game ranks in the WOM clan.


## Features

*   **Automatic Role Synchronization:** Syncs current Novus members daily using the WOM API. Historical clan activity and verified rejoin resets are checked hourly.
*   **Focused Discord Commands:** Operational membership, trial, verification and ticket commands.
*   **Nickname Enforcement:** Option to enforce member nicknames to match their RuneScape Name (RSN).
*   **DM Notifications:** Users can opt-in to receive direct messages when their roles are changed.
*   **Inactivity Reminders:** Admins can be prompted to re-sync their WOM group if it becomes inactive.

## Getting Started

### Prerequisites

*   Python 3.8+
*   [Docker](https://www.docker.com/) & [Docker Compose](https://docs.docker.com/compose/) (for Docker setup)

### Installation & Configuration (Standard Setup)

1.  **Clone the repository:**
    ```bash
    git clone <repository-url>
    cd <repository-directory>
    ```

2.  **Install dependencies:**
    ```bash
    pip install -r requirements.txt
    ```

3.  **Configure the bot:**
    -   Open the `config.env` file and fill in the required values:
        -   `DISCORD_BOT_TOKEN`: Your Discord bot token.
        -   `WOM_API_KEY`: Your Wise Old Man API key.
        -   `BOT_OWNER_ID`: Your Discord user ID for owner-level commands.

## Running the Bot

### Standard Setup

Once you have configured your `.env` file, you can run the bot with:

```bash
python3 main.py
```

### Docker Setup

1.  **Configure the bot:**
    -   Open the `config.env` file and fill in the required values as described in the standard setup.

2.  **Build and start the services:**
    ```bash
    sudo docker-compose up --build -d
    ```

3.  **Stopping the services:**
    ```bash
    sudo docker-compose down
    ```

## Available Discord Commands

Core Novus staff commands include:

* `/audit`: Review current Novus WOM accounts and eligible linked Discord members.
* `/autolink`: Reconcile verified WOM links, Discord nicknames, tenure and roles in one pass.
* `/linkuser`: Staff-only verified individual account linking.
* `/rsn` or the green Verify Your RSN button: Member self-service verification and nickname synchronization.

The scheduled daily audit and automatic synchronization remain active without a slash command.

Historical tenure runs automatically, without a staff command. Every confirmed genuine departure starts a new tenure stint on the latest verified in-game rejoin, independent of CP grace; verified founder account ownership and confirmed name changes preserve continuity. Retrospective tenure-only corrections use explicit evidence, and the departure guard records verified member-wide absences for future returns. Legacy historical calculations still require evidence and are not a substitute for verification. The first-rejoin 48-hour Clan Points grace is independent of tenure and is evaluated separately. Only confirmed stable WOM identity, departure and fresh in-game join evidence qualify; name changes or roster omissions alone do not count. Earlier departures retain the prior rule and confirmed reset history. The bot
periodically imports WOM group join and leave activity in small, API-friendly
batches and accumulates separate periods of confirmed Novus membership. Time
spent outside Novus is not credited. The daily rank sync uses the recovered
tenure to grant due promotions and adjusts tenure roles only after verified resets; the hourly history pass retries affected role changes.

Historical coverage depends on the events WOM actually recorded. The bot
preserves observed periods going forward even if older activity is incomplete.
Group membership timestamps can differ slightly from in-game clan dates.

The operational allowlist in `main.py` controls Discord slash-command registration. Unlisted diagnostic commands are not published.

## Private prelaunch migration evidence

When the explicitly configured audit run and Council website run match, the existing evidence-only RuneProfile audit can refresh its immutable provider snapshot after 48 hours, for the first 14 days from the pinned baseline. At most one attempt per UTC day is persisted across restarts; the prior valid snapshot remains selected when a refresh is paused or unavailable. Council readback chooses the newest complete scoped snapshot within seven days and uses fresh roster/ledger reconciliation separately. This does not send reminders, award CP, or change roles.

## Native information commands

`!reqs`, `!trial`, `!ranks`, `!welcome`, `!icon`, and `!banner` use consistent Novus branding. They are disabled by default during the MEE6 migration. Enable only after validating artwork and message-content intent; restrict initial testing with `NOVUS_NATIVE_INFO_CHANNELS` and `NOVUS_NATIVE_INFO_ENABLED=true`. Server-wide activation requires explicit `NOVUS_NATIVE_INFO_GLOBAL=true` and no channel restriction. Keep the existing ranking policy until Council approves its replacement.

## License

This project is open-source and available under the MIT License.
