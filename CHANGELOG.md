# Changelog

## 0.4.1 (29 November 2026)

A code review found these. Each fix has a test that fails without it.

| What changed | Why |
|---|---|
| A To watch collection that cannot be set up is taken back or finished on a later pass, and what is unfinished is saved across restarts. If Plex's answer to creating it is lost, the half-made collection is deleted, but only one that is new, called "To watch", without a label, holding exactly the requested titles, and the only such match. | A failure part-way left an unlabelled collection that was never cleaned up, and the next pass made a second one. |
| Failing to set the order or the shelf's position is logged and the row is kept. | These only change how a row looks, so they must not stop it appearing. |
| After Home Assistant restarts, the card subscribes again and redraws with fresh picture links. | An open card stopped updating and lost its pictures for up to six hours. |
| Sample data, tests and pictures are invented, and the tools write pictures of a real server only to a folder git ignores. The dashboard picture was removed from the README until it is drawn again from the sample data. | A public project must hold no viewing history or server details. |

The project history was restarted from this version, so earlier versions and releases are no longer published.
