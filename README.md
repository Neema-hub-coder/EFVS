# EFVS Cooperative

A local website for three cooperative members to record savings contributions, review payments, and keep a shared activity journal. Data is stored in a local SQLite database.

## Run locally

1. Install Python 3.10+ and the project dependency:

   ```sh
   python -m pip install -r requirements.txt
   ```

2. Start the website:

   ```sh
   python app.py
   ```

3. Open <http://127.0.0.1:5000>. On first visit, set up all three member accounts and select the designated approver.

The database and generated session key are stored in the `instance/` folder. Keep that folder private and back it up regularly. The app binds to this computer by default. To allow other devices on a trusted local network to connect, set `HOST=0.0.0.0` before starting it and use the computer's local network address. Do not expose this development server directly to the public internet.

## Workflow

- Each member signs in and can submit a dated savings amount in whole RWF.
- Only the designated approver can approve savings entries, including their own. The reviewer is recorded with each decision.
- The designated approver selected during first-time setup automatically manages outside funds. The Outside funds page shows who that is. Only this member can add an outside-fund receipt; these entries are tracked in their own ledger and never count as member savings.
- Only the member account named Fidelia can edit or archive savings, activities, and outside-fund records. The record manager is identified during setup; on an existing database, startup migration grants this role to the unique member whose name contains “Fidelia”.
- Use **View archived** to restore an entry; archiving does not permanently erase it. Editing an approved savings payment returns it to pending so the designated approver can review the changed amount/date/note.
- Rejections require a reason. Only approved entries count toward the displayed savings total.
- Any member can record an activity with a date, description, participants, and optional notes.

## Tests

Run the workflow tests with:

```sh
python -m unittest discover -s tests
```
