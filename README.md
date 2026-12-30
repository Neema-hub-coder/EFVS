# EFVS Limited Company

A website for company members to record savings contributions, review payments, and keep a shared activity journal. The initial setup creates three member accounts. New people can request a member account, which Fidelia must approve before they can sign in. Data is stored in a local SQLite database.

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
- The **Dashboard** is an additional private area for Our goals, Overview, Savings, Outside funds, Debts, and Activities. Members must enter the shared company password to open these pages, including by direct URL; access remains unlocked until sign-out. The records manager sets or changes the password, which is stored as a password hash. Approved visitors can browse About us, Members, their own visitor area, and read Trends; they can open the same Dashboard pages in read-only mode only after entering the company password.
- The **About us** page describes EFVS's monthly saving purpose and shared vision of starting future businesses to develop members, families, and the community.
- **Our goals**, shown below Members, is a shared list of future projects and businesses with target dates and progress statuses. All members can view goals; only Fidelia can add, edit, or delete them.
- **Trends** is a shared, scrollable feed where members can post development news, project and business ideas, and optional photos. Signed-in members can read all posts without the feed making the page taller; each member can edit or delete only their own posts.
- The unlocked Dashboard landing page displays read-only percentage bar charts for approved savings, outside funds, outstanding debt balances, and goal progress, plus a six-month activity-by-month bar chart. The charts use active, non-archived records; pending or rejected savings are excluded. Use the Dashboard shortcut menu to open the detailed pages.
- Members sign in with their username. New people use **Create account** to submit their name, desired username, email, and password, with optional phone and location. Their request appears in Fidelia's **Visitors** space, not in Members. Fidelia records their website role while approving and can delete pending requests or approved visitor accounts there; approved visitors can sign in with their username or email and access the public-only visitor area.
- Only the designated approver can approve or restore savings payments, including their own. The reviewer is recorded with each approval decision. Any signed-in member can edit or archive a payment while it is pending, except the approver can only edit or archive their own pending payments. Approved payments cannot be edited or archived. Any signed-in member can permanently delete an archived payment.
- The designated approver selected during first-time setup (Vainqueur) manages outside funds. Only this member can add, edit, archive, restore, or permanently delete outside-fund entries. Permanent deletion is available only for archived entries. These entries are tracked in their own ledger and never count as member savings.
- The **Debts** page tracks both money EFVS lends and money EFVS borrows, including the other person's name, date funds were received, original amount, and repayment due date. Fidelia can add or edit debt records, archive them, and enter dated partial or full repayments. Members can view balances and repayment history.
- Only the member account named Fidelia can manage activities. The record manager is identified during setup; on an existing database, startup migration grants this role to the unique member whose name contains “Fidelia”.
- All signed-in members can view the member directory and profile contact information and edit only their own name and contact details. No member, including Fidelia, can edit another member's profile. Self-service edits cannot change login credentials, account status, or permissions. Fidelia reviews visitor requests from **Visitors** and can add members from **Members**. Positions are free-text display labels and do not change account permissions. Members added by Fidelia start active; inactive accounts cannot sign in while their ledger history is retained. Existing accounts stay active after profile migrations.
- Fidelia can permanently remove any approved member from the Member Management section below the member directory, including the designated approver, records manager, or herself. Removal deletes that member's linked savings, debts and repayments, authored or archived activities, outside-fund records, Trends posts and photos, and activity participation links. Removing the approver or records manager can leave that role unassigned; removing the current records manager signs out that account.
- Use the **Members** link to see each member's name, phone, email, location, position, and account status. Each member can use **Edit my profile** on their own card to update their name and contact information. Fidelia can add a member with a username and initial password.
- Use **View archived** to restore or permanently delete archived savings. Only the designated approver can restore; any signed-in member can delete an archived payment. Archiving does not permanently erase a payment.
- Rejections require a reason. Only approved entries count toward the displayed savings total.
- Only Fidelia can add, edit, archive, restore, or permanently delete an activity with its participant links. The activity form records a date, description, participants, and optional notes. All members can view the activity history and member directory.
- Trend photos (JPEG, PNG, GIF, or WebP) and reading files (PDF, EPUB, DOCX, RTF, or TXT) can be shared with each post, up to 25 MB per upload. Files are stored in the private `instance/trends/` folder and can be accessed by signed-in members.

## Tests

Run the workflow tests with:

```sh
python -m unittest discover -s tests
```
