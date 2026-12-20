# Demo script (about 10 minutes)

A walkthrough for showing the live app to someone. Each step says what to click, what to say,
and what to point at.

Live app: https://masala-macros-afgfgbeuarhacphe.westus2-01.azurewebsites.net

Code: https://github.com/Dj112002/masala-macros

## Before you start

- **Open the site 2 minutes early.** The free Azure tier sleeps when idle, and the first load can
  take about a minute. After that, pages load in about a second.
- **Use a fresh browser window** (for example a Chrome Incognito window). Profiles are saved in the
  browser, and once one exists the Home page jumps straight to *Analyze a meal*. A fresh window
  lets you show the welcome page and create a profile from scratch.
- **Have 2–3 meal photos ready on your computer.** The evaluation photos in
  `evals/dataset/images/` in your local copy of the repo work well (they are not in git, so copy
  them somewhere easy to find). This script uses:
  - `dal_rice_aloo_cucumber.jpeg`: an everyday plate of simple foods
  - `chicken_biryani.jpg`: a mixed dish
  - `Pizza.jpg` (optional): a veg paneer pizza, which is really an AVIF file with a .jpg name
- **Each analysis calls paid APIs** (OpenAI, USDA). It costs about $0.0003 for foods the app has
  seen before, and about $0.01 extra for each *new* mixed dish. It takes about **5–7 seconds**
  for known foods, longer (10–20 s) for a dish it has never seen. To make the live demo fast, run
  the biryani photo **once beforehand**, so its nutrition is already saved.
- The site allows **10 analyses per minute and 100 per day** from one network, so don't practise
  too many times right before the demo.

## The one-sentence pitch (say this first)

> "This is a meal-photo nutrition app. **AI recognises the food, but the numbers come from real
> sources like the USDA database, every number shows where it came from, and a profile adds
> personal targets, allergy alerts and short advice.**"

## Step 1: The welcome page (30 seconds)

**Open:** the live link in your fresh window.

**Say:** "It's called Masala Macros, *'Desi food, real numbers.'* It works with any cuisine, but
I made sure it handles South Asian food well, which many nutrition apps get wrong."

**Point at:**

- The three buttons: **Analyze a meal**, **Get started** (create a profile) and **How it works**.
- The line *"Profiles stay on this device. We don't store your photos."*
- The three cards at the bottom: profile (optional), upload a photo, get your breakdown.

## Step 2: A quick analysis with no profile (about 2 minutes)

**Click:** **Analyze a meal**.

**Say:** "You don't need an account or a profile for a basic breakdown."

1. Point at the top line: *"Quick meal analysis · Set up a profile for personal targets"*.
2. Click **Choose a meal photo** (or drag the file onto the box) and pick
   `dal_rice_aloo_cucumber.jpeg`.
3. A preview appears with a box labelled **Anything we should know? (optional)**. Leave it empty
   for now.
4. Click **Analyze meal**. While it works, the spinner shows messages like *"Identifying the
   foods…"* and *"Looking up nutrition…"*.

**What you should see** (the exact numbers and names will vary a little each time):

- A dish title and the total calories, with **Protein, Carbs, Fat and Fiber** tiles.
- Under **Items in this meal**, separate items such as dal, rice, aloo (potato) and cucumber,
  each with its own calories and grams.
- A small **source badge** on each item. For simple foods like rice and cucumber, expect a green
  **USDA** badge with a link you can click to open the USDA record.

**Say:** "The AI only looks at the photo to name the foods and guess the portion size. The
nutrition per 100 grams comes from the USDA FoodData Central database. Each item says where its
numbers came from, and you can click through and check."

## Step 3: Fix the AI's guesses (about 1 minute)

**Say:** "Portion sizes from a photo are never perfect, so everything is editable."

**Click, in order:**

1. On the rice, click **+** a few times (or type a new number in the grams box). The item calories
   and the totals at the top change **instantly**. "That's plain arithmetic in the browser, no new
   AI call."
2. Next to **I ate:**, click **½**. "If I only ate half the plate, one tap halves everything."
   Then click **All** to go back.
3. If a section called **Maybe not part of this meal** appears, point at it: "Things the AI saw
   in the photo but doesn't think I ate, like a garnish or something in the background. They're
   not counted unless I click **Include**."

Scroll down and point at **What we assumed** (if shown), the **Sources:** line, and the note
*"Estimates only, not medical advice."*

**Say:** "Corrections like 'rice 160 g → 220 g' are saved anonymously, so I can see where the AI's
portion guesses are off and improve the prompts."

## Step 4: Create a profile (about 1.5 minutes)

**Click:** **Profiles** in the top menu (or **Set up a profile** on the result). The wizard opens:
*"Hi there! Let's set up your profile."*

Fill it in quickly. These values set up the next step nicely:

| Step | What to enter |
|---|---|
| 1 About | Nickname `Me`, Age `30` → **Next** |
| 2 Your body | Sex: any, Height (cm) `170`, Weight (kg) `75`, Activity level **Lightly active** → **Next** |
| 3 Any health conditions? | **High blood pressure** → **Next** |
| 4 Allergies & diet | Allergies: **Dairy / lactose**. Diet: **Vegetarian** → **Next** |
| 5 Your goals | Main weight goal: **Lose weight**. Also interested in: **Eat healthier** → **Review** |
| 6 Review your profile | Check it, then **Save profile** |

**Point at, on step 2:** the green box with **BMI** and **BMR**, which appears as you type.

**Say:** "Daily calorie and nutrient targets are calculated by standard formulas in Python, not
by the AI. The profile is stored **only in this browser**. When I analyze a meal, the health
details are sent with that one request and not stored on the server. The nickname is never sent."

After saving, it goes straight to **Analyze a meal**. Point at:

- *"Analyzing for you"* at the top, and **Your daily targets** (Calories, Protein, Carbs, Fat,
  Fiber, Sodium) at the bottom.
- The **For: Me** button in the header. "You can add up to 10 people, for example family members,
  and switch between them here."

## Step 5: A personalised analysis (about 2.5 minutes)

**Click:** **Choose a meal photo** and pick `chicken_biryani.jpg`.

In **Anything we should know?**, type:

```
Is this okay for my dinner tonight?
```

**Click:** **Analyze meal**.

**What you should see:**

1. **Amber diet warning:** *"Not vegetarian: Contains meat"*, *"In: Chicken biryani"*.
   **Say:** "This warning comes from Python keyword rules, not the AI, so it's predictable. The
   word 'chicken' is in a meat list."
2. **Source badge on the biryani:** a blue **Web · N sources** badge, with links. **Say:** "USDA
   doesn't really have biryani, so for mixed dishes it searches trusted nutrition websites. If
   the sources disagree, it shows a range instead of pretending to be exact." (If you see
   *"Sources differ, range shown"*, point at it.)
3. **The 💡 advice line** and, below it, the **💬 answer** to your question, under *"Your note:"*.
   **Say:** "This is the only part the AI writes. It's limited to two short sentences, and
   Python checks it before it's shown: no medicines, no diagnoses, no 'this is safe for your
   allergy' claims."
4. **% of daily needs:** each tile shows *"% daily"*, and the total says *"% of your daily
   calories"*. Anything over 100% of a limit turns amber.

If something like jalebi appears under **Maybe not part of this meal**, mention it: "The jalebi is
on the side of the photo. It's not counted unless I say I ate it."

### Now show the allergy alert

1. Click **+ Add item**. Type `raita` in **Food name**, `100` in **Grams**, and click **Add**.
2. The new item shows *"Looking up…"*, then gets its nutrition.
3. About 1.5 seconds after you stop editing, the advice shows *"Updating advice…"*, and a **red
   alert** appears at the top: *"Allergen alert: Dairy / lactose"*, *"May be in: Raita"*.

**Say:** "The profile says dairy allergy, and raita is a yogurt dish. The rules have a list of
dairy words, including South Asian ones like dahi, paneer and ghee. Rules always win: the AI can
add 'may contain' warnings, but it can never remove one."

## Step 6 (optional): A tricky file (Pizza.jpg, 1 minute)

**Click:** **Analyze another photo**, then choose `Pizza.jpg`.

**Say:** "This was a real phone photo. It's actually an AVIF image with a .jpg name. The server
checks the real file content, not the name, accepts JPG, PNG, HEIC, WEBP and AVIF, and shrinks
the photo before sending it to the AI, which keeps it cheap. It also strips hidden data like GPS
location, and the photo is never stored."

**Expect:** a paneer pizza, and with the same profile a red **Dairy / lactose** alert (paneer and
cheese are dairy).

## Step 7: About & privacy (30 seconds)

**Click:** **About** in the top menu.

**Point at:**

- **How it works:** the four steps, including *"When sources disagree, we show you a range
  instead of pretending to be exact."*
- **Your privacy:** profiles stay in the browser, photos are processed and discarded.
- The amber **Important** box: estimates only, not medical advice.

## Step 8: What's under the hood (about 1.5 minutes, no clicking)

**Say:** "Here's what one analysis does."

1. **Recognise:** OpenAI's vision model names each food and estimates grams. It doesn't produce
   the nutrition numbers.
2. **Look up each food, in parallel, and stop at the first answer:**
   1. The app's own **saved food table** (free and instant).
   2. **USDA FoodData Central**, where a small AI step picks the right USDA entry. This is skipped
      for mixed dishes like biryani.
   3. **Trusted websites** through OpenAI web search, only from an allowlist (USDA, UK and Indian
      government food tables, Nutritionix, Open Food Facts and others). Tavily search is
      built in as an optional second source, switched off by default.
   4. If all of those fail, an **AI estimate**, clearly marked with an amber **AI estimate**
      badge and *"Treat as a rough guess."* It's never saved as trusted data.
3. **Add up** the portions in Python.
4. **Personalise:** targets from formulas, allergen and diet warnings from rules, and one short
   advice line from the AI, checked by guardrails.

**How it avoids made-up numbers:** "Before a number from a website is used, it must pass five
checks: the site is on the allowlist, the calories and protein actually appear in the page text,
per-serving values are converted to per 100 g, protein×4 + carbs×4 + fat×9 roughly matches the
calories, and the values are physically possible. AI estimates must pass the same sanity checks,
or they're thrown away."

**Cost and speed:** "About $0.0003 per photo for foods it has seen before, plus about one cent the
first time it sees a new mixed dish. Results are saved, so the second biryani is cheap and fast.
Failed web searches are remembered for 24 hours so they aren't paid for twice. The endpoints that
cost money (analyze, food lookup and advice) are also rate-limited per IP address."

## Closing summary (say this at the end)

- **Real data:** nutrition comes from USDA and trusted websites, and every item shows its source.
  When nothing is found, the AI estimate is clearly labelled.
- **Safe design:** the AI recognises food and writes one line of advice. Python does the maths,
  the targets, the allergy and diet rules, and checks the advice before it's shown.
- **Private:** no accounts. Profiles stay in the browser, and photos aren't stored.
- **Tested and deployed:** about 290 automated tests, an evaluation set with a quality gate, and
  every push to `main` auto-deploys to Azure through GitHub Actions.

## Questions you might get

| Question | Short answer |
|---|---|
| "How is it built?" | Flask (Python) with server-rendered pages, Alpine.js and Tailwind in the browser, SQLite for the saved food table. Runs with gunicorn on Azure App Service, deployed by GitHub Actions on every push to `main`. A Docker setup is included too. |
| "How accurate are the numbers?" | Nutrition per 100 g comes from USDA or trusted sites, so it's as good as those. The weak spot is portion size from a photo, which can be off by 20–30%. That's why every portion is editable and the app says so on the About page. |
| "Why USDA, OpenAI web search and Tavily?" | USDA is free, official and detailed, but poor for mixed dishes like biryani. Web search fills that gap, limited to an allowlist of trusted sites. Tavily is an optional second search source that can be switched on with a setting. |
| "What if the AI makes up a number?" | Website numbers must actually appear in the page text and pass energy and plausibility checks. An AI estimate is only the last resort, it's labelled, and it's never saved as trusted. |
| "What if an outside service is down?" | Each lookup step has a timeout. If one fails, it's logged and the next step is tried, so one broken service doesn't break the meal. If the vision step fails, the user gets a clear "please try again" message. |
| "How did you test it?" | About 290 pytest tests (278 unit and API tests plus 12 browser tests, counted with `grep "def test_"`; outside APIs are replaced with fakes). There's also `make eval`, which runs labelled test photos and advice scenarios with an AI judge and fails if quality drops below thresholds in `config/evals.yaml`. |
| "Where are the API keys?" | In Azure App Service settings and a local `.env` that git ignores. Never in the code. In production, `/health` only says "ok" and doesn't show which keys are set. |
| "Is it secure?" | Strict security headers (CSP), no third-party scripts (Alpine is bundled), uploads checked and limited to 10 MB, rate limits on the endpoints that cost money, and no personal data stored on the server. |
| "Why are profiles only in the browser?" | Health data is sensitive. Not storing it means there's nothing to leak and no login needed. The downside is profiles don't sync between devices. |
| "What would you do next?" | Better portion estimates (for example a reference object in the photo), saving meal history (that needs accounts and careful privacy work), a paid hosting tier so there's no cold start, and a shared rate-limit store if it runs on several servers. |

## Tips

- If the first page takes a minute to load, that's the free tier waking up. Say so and keep
  talking.
- Results vary slightly between runs (AI recognition). Describe what you *see*, not exact numbers
  from this script.
- On the live site there's no "Developer info" panel with timings and costs. That only shows
  when running locally. Quote the numbers from the README instead.
- To reset after the demo: **Profiles** → **Delete** on each profile, or just close the Incognito
  window.
