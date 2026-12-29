# Marquee — your movie shelf 🎬

**Live site:** https://marquee-site-gc3-intranet.vercel.app (Vercel project
`marquee-site`, `gc3-intranet` team, built from this `movies/` folder on every
push to `main`). There is an older copy at https://marquee-gc3-intranet.vercel.app.
The GitHub Pages workflow has never deployed successfully, and the Netlify
project `marquee-movies` was never published; neither is the live site.

**Where your ratings live:** PD's Supabase database (project
`gc3-sermon-library`, `eibrykdamgyoylnqknao`), tables `marquee_movies` (one row
per film: rating, loved, owned, note, full app record), `marquee_meta`
(settings incl. the TMDB key, skips, taste notes) and `marquee_pending`
(titles waiting to be matched to a TMDB id the next time the app is opened),
plus `marquee_owned` (movies and shows he owns on YouTube and Apple; movies are
marked owned on the shelf and removed from the table, shows stay there).
Row-level security lets only PD's own Google accounts read or write them.
Sign in with Google in the app; every change saves a few seconds later, and
any ratings already in that browser are saved the moment you sign in.

A personal movie website that lives in one file (`index.html`). It lets you:

- **Rate movies you've seen** — tap the stars, done. Tap the same star again to clear.
- **Mark movies you own** — and note *where* you own them (Google Play / YouTube,
  Apple TV, Prime Video, disc, other).
- **Get picks chosen for your taste, refreshed every day**:
  - *Picked for you tonight* — based on what you rated 4–5 stars
  - *Hidden gems you might've missed* — lesser-known movies that fit your taste
    (the "I almost missed *Tuner*" shelf)
  - *New & worth a look* — releases from the last ~3 months sorted for you,
    so nothing slips by
  - *Keep training my taste* — a daily queue of movies to quick-rate
    (or tap "Haven't seen it" to skip)
- **Add a note** on any movie ("loved the tension, hated the ending") — optional;
  stars alone are enough.
- **See where to stream / rent / buy** any movie (from TMDB's JustWatch data).
- **Search every movie ever made** via TMDB, the open movie database.

Everything you rate, love and own is saved to your database once you sign in
with Google; the browser keeps a copy so the site stays fast.

## Getting started

1. Open `index.html` in any browser — or better, deploy it (see below) so it's
   on your phone too.
2. First launch walks you through getting a **free TMDB API key** (~2 minutes at
   themoviedb.org → Settings → API). Paste it once; it stays in your browser.
3. Rate a handful of movies on the **Tonight** tab. After ~3 ratings the
   recommendation shelves light up, and they sharpen with every rating.

## "How do I show you which movies I own?"

Google Play/YouTube and Apple don't let outside apps read your purchase
library — there's no API for it. The practical route is built into
**Settings → Import the movies I own**:

1. **Google Play / YouTube:** go to `youtube.com/feed/purchases` (or Google
   Takeout → "Google Play Movies & TV") and copy your titles.
2. **Apple TV:** TV app → Library → Purchased, copy the titles.
3. Paste them into the import box (one per line, year optional like
   `Heat (1995)`), pick which store they came from, and Marquee matches each
   one to the right movie with poster and all. Unmatched lines are flagged so
   you can fix them.

## Deploying it as a real website

Any static host works — it's a single HTML file:

- **Vercel:** `npx vercel deploy movies/` (or drag the folder into vercel.com/new)
- **GitHub Pages:** repo Settings → Pages → serve from the branch, then visit
  `/movies/`
- **Netlify:** drag the `movies` folder onto app.netlify.com/drop

Sign in with Google on each device and your shelf follows you. Before Dec
2026 the data was per-browser only (localStorage key `marquee.v1`), which is
how ratings were lost; signing in on an old device uploads whatever it still has.

## Notes for future work

- "Push me a suggestion every morning" needs a small server or scheduled job —
  today, picks refresh daily whenever you open the site (deterministic by date).
- Ratings are whole stars 1–5 by design: fast to tap, easy to reason about.
- All TMDB responses are cached in localStorage (~24h) to keep it fast and
  gentle on the free API tier.
