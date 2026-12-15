# Focus Day demo

Focus Day is a planning agent for students and small project teams who keep
their work on a Trello board. You tell it in plain English what your day looks
like. It proposes focus blocks for your Trello cards around your busy time,
and once you approve, it books them in Google Calendar and saves a standup note
to Dropbox.

This recording shows the main scenario, **plan a focus day**, on the deployed
product, using `focus-day` 1.0.0 installed with Homebrew.

![Focus Day: ask the agent to plan the day, review the preview, approve, then see the blocks in Google Calendar and the standup note in Dropbox](img/focus-day-demo.gif)

## What happens in the recording

1. **Ask.** On the **Agent** tab, type:
   `Plan my focus day for today. I am busy between 11am and noon so nothing should happen then.`
2. **Review the preview.** The agent reads the cards on the chosen Trello
   list and proposes three focus blocks (09:00–10:30, 12:00–13:30 and
   13:30–15:00), leaving 11:00–12:00 free. It also shows the standup note it
   will write. The preview says `nothing has been booked or changed yet`.
3. **Approve.** Press **Approve focus day**. The agent replies
   `Booked 3 calendar blocks. Standup document: /standup-2026-12-06.md`.
4. **See the result.**
   - The Trello list holds the cards that were planned.
   - **Google Calendar** has the three `Focus: <card title>` blocks at the
     proposed times.
   - **Dropbox** has `standup-2026-12-06.md` in the app's `Focus-Day`
     folder.

## Try it yourself

1. Install `focus-day` for your computer: [INSTALL.md](INSTALL.md).
2. Follow [GETTING_STARTED.md](GETTING_STARTED.md) to sign in, connect
   Trello, Google Calendar and Dropbox, and run this scenario. The guide also
   covers asking when a card is scheduled and reporting progress on a card.

## Before you try it

- You need a Google account, a Trello account and a Dropbox account (the
  free plan is enough). **Each group shares one Google account** to sign in,
  because sign-in has a user cap. Everyone in the group then shares the same
  plans and connections, so take turns.
- Google shows **"Google hasn't verified this app"** when you connect Google
  Calendar. Choose **Continue** (or **Advanced**, then **Go to ...**).
- The services sleep when idle and can take up to a minute to wake.
  [GETTING_STARTED.md section 3](GETTING_STARTED.md#3-wake-the-services-and-start-the-app)
  shows how to wake them first.
- Each account can book **one focus day per calendar day**.
- You can report progress only on cards in your own booked plan, and
  reporting a card 100% done **deletes it from Trello**.
- The shared **OSPSD-class-list** needs an invite to its Trello board: email
  [ta2585@nyu.edu](mailto:ta2585@nyu.edu). After accepting, open the board
  and click **Join board**, or the list will not appear in Focus Day.

Questions or problems: the
[support thread](https://github.com/Tyler-Arciniaga/OSPSD-Team-4/discussions/175).
