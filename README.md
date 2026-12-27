# EFVS Limited Company

A website for company members to record savings contributions, review payments, and keep a shared activity journal. The initial setup creates three member accounts. Visitors can register for separate public-only access; they cannot view member or financial records. Data is stored in a local SQLite database.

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
- After signing in, members see a welcome page and must choose **Continue to your workspace** before using the company pages.
- The Overview shows approved savings, outside funds, and a combined account total calculated as approved savings plus active (non-archived) outside funds. Pending or rejected savings are not included.
- Visitors can register with their name, email, and password. Visitor accounts can see public information only; member profiles, savings, debts, and internal activities remain restricted to signed-in members.
- Only the designated approver can approve savings entries, including their own. The reviewer is recorded with each decision.
- The designated approver selected during first-time setup automatically manages outside funds. The Outside funds page shows who that is. Only this member can add an outside-fund receipt; these entries are tracked in their own ledger and never count as member savings.
- The **Debts** page tracks both money EFVS lends and money EFVS borrows, including the other person's name, date funds were received, original amount, and repayment due date. Fidelia can add or edit debt records, archive them, and enter dated partial or full repayments. Members can view balances and repayment history.
- Only the member account named Fidelia can edit or archive savings, activities, and outside-fund records. The record manager is identified during setup; on an existing database, startup migration grants this role to the unique member whose name contains “Fidelia”.
- All signed-in members can view the member directory and profile contact information. Fidelia can add members or edit profiles. Visitor signups are separate from member accounts; Fidelia can remove pending visitor signups from the Members page. Existing legacy pending member requests can still be approved or removed. Positions are free-text display labels and do not change account permissions. Members added by Fidelia start active; setting an approved account inactive blocks future sign-ins while retaining its ledger history. Existing accounts stay active after profile migrations.
- Fidelia can permanently remove any approved member from the Member Management section below the member directory, including the designated approver, records manager, or herself. Removal deletes that member's linked savings, debt and repayment records, authored or archived activities and outside-fund records, and activity participation links. Removing the approver or records manager can leave that role unassigned; removing the current records manager signs out that account.
- Use the **Members** link to see each member's name, phone, email, location, position, and account status. Fidelia can add a member with a username and initial password. When editing an existing profile, login credentials are hidden and unchanged.
- Use **View archived** to restore an entry; archiving does not permanently erase it. Editing an approved savings payment returns it to pending so the designated approver can review the changed amount/date/note.
- Rejections require a reason. Only approved entries count toward the displayed savings total.
- Only Fidelia can add an activity with a date, description, participants, and optional notes. All members can view the activity history and member directory.

## Tests

Run the workflow tests with:

```sh
python -m unittest discover -s tests
```
