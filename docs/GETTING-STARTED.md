# Getting started with Draftweaver (group members)

Draftweaver is your group's League of Legends analysis app. It runs on your Windows PC and reads the group's
match data from the group server over HTTPS. You do not need a Riot API key.

## What you need

* Windows 10 or 11.
* [Python](https://www.python.org/downloads/) 3.11 or newer (during setup, tick **Add python.exe to PATH**).
* [Node.js](https://nodejs.org/) 22 LTS or newer.
* From your administrator: the Draftweaver zip, the server address, and a one-time **invitation code**.

## Install (once)

1. Unzip `Draftweaver-desktop-….zip` somewhere permanent, for example `Documents\Draftweaver`.
2. Double-click **Install Draftweaver.cmd** in that folder. It takes a few minutes and puts a **Draftweaver**
   shortcut on your desktop.

## First start

1. Open Draftweaver from the desktop shortcut.
2. On the welcome screen, enter the server address you were given.
3. Choose **I have an invitation**, then enter the code, a username, a display name and a password.
   The code works once. Your password is never stored on the PC; the sign-in is kept encrypted with Windows.
4. Open **Account › My League accounts**, type your Riot ID (`Name#TAG`), pick your server and choose
   **Link my account**. If the group does not track it yet it shows *Waiting for lookup* for a few seconds while
   the server looks it up with Riot; then your administrator approves it. (If it is already in the list, you can claim it instead.)
   Your games appear after the next synchronisation.

## Everyday use

* **Overview**: recent form, goals and what to work on.
* **Match history**: every stored game with a full breakdown, including team contribution.
* **Community** and member profiles: the group's members and their stored games.
* **Labs**: Duo Lab, Team Lab (pick who is available tonight) and Draft Buddy. In Draft Buddy, tick **Follow
  champion select** and the board fills itself from the League client on your PC during champ select (read on your
  PC only, never uploaded). If League is not in `C:\Riot Games\League of Legends`, set the environment variable
  `RIFTLAB_LEAGUE_DIR` to its folder.

## Updating

Unzip the new release over the old folder and run **Install Draftweaver.cmd** again. Your sign-in and settings
are kept (they live in your Windows profile, not in the app folder).

## Problems

* **Server offline**: check that the HTTPS server address is correct and contact the host if it is unreachable.
* **Invitation not accepted**: codes are single-use and expire; ask your administrator for a new one.
* **Install failed**: make sure Python and Node.js are installed, then run the installer again.
