# Try it yourself: step-by-step walkthrough (about 10 minutes)

A guided tour of the live app. Each step says what to click and what you'll see.

Live app: https://masala-macros-afgfgbeuarhacphe.westus2-01.azurewebsites.net

Code: https://github.com/Dj112002/masala-macros

## What this app does

Masala Macros analyzes a photo of a meal and shows its calories and nutrients, item by item. An
AI model recognises the foods and estimates portions, while the nutrition values come from
sources such as the USDA FoodData Central database, and each item shows where its numbers came
from. An optional profile adds daily targets, allergy and diet warnings, and a short line of
advice.

## Before you start

- **The first load can take about a minute.** The app runs on a free Azure tier that sleeps when
  idle. After it wakes up, pages load in about a second.
- **Use a fresh browser window** (for example a Chrome Incognito window). Profiles are saved in
  your browser, and once one exists the Home page jumps straight to *Analyze a meal*. A fresh
  window lets you see the welcome page and create a profile from scratch.
- **Have 2–3 meal photos of your own ready**, for example:
  - a plate of simple foods, like dal, rice and a vegetable
  - a mixed dish with meat, like chicken biryani (used in step 5)
- **An analysis takes about 5–7 seconds** for foods the app has seen before, and longer
  (10–20 seconds) for a dish it has never seen.
- The site allows **10 analyses per minute and 100 per day** from one network.
- All results are **estimates, not medical advice**.

## Step 1: The welcome page

**Open** the live link in your fresh window.

You'll see the name *Masala Macros* and the tagline *"Desi food, real numbers."* It works with any
cuisine, and is built to handle South Asian food well.

Look for:

- The three buttons: **Analyze a meal**, **Get started** (create a profile) and **How it works**.
- The line *"Profiles stay on this device. We don't store your photos."*
- The three cards at the bottom: profile (optional), upload a photo, get your breakdown.

## Step 2: A quick analysis with no profile

**Click** **Analyze a meal**. You don't need an account or a profile for a basic breakdown.

1. The top line reads *"Quick meal analysis · Set up a profile for personal targets"*.
2. Click **Choose a meal photo** (or drag the file onto the box) and pick your plate of simple
   foods.
3. A preview appears with a box labelled **Anything we should know? (optional)**. Leave it empty
   for now.
4. Click **Analyze meal**. While it works, the spinner shows messages like *"Identifying the
   foods…"* and *"Looking up nutrition…"*.

**What you'll see** (exact numbers and names vary a little each time):

- A dish title and the total calories, with **Protein, Carbs, Fat and Fiber** tiles.
- Under **Items in this meal**, separate items (for example dal, rice, potato and cucumber), each
  with its own calories and grams.
- A small **source badge** on each item. For simple foods like rice and cucumber, expect a green
  **USDA** badge with a link you can click to open the USDA record.

This shows the split of work: the AI only looks at the photo to name the foods and guess the
portion size. The nutrition per 100 grams comes from the USDA FoodData Central database.

## Step 3: Fix the AI's guesses

Portion sizes from a photo are never perfect, so everything is editable.

1. On one item (for example the rice), click **+** a few times (or type a new number in the grams
   box). The item calories and the totals at the top change **instantly**. This is plain
   arithmetic in the browser, with no new AI call.
2. Next to **I ate:**, click **½**. Everything is halved, as if you only ate half the plate. Then
   click **All** to go back.
3. If a section called **Maybe not part of this meal** appears, it lists things the AI saw in the
   photo but doesn't think you ate, like a garnish or something in the background. They're not
   counted unless you click **Include**.

Scroll down to see **What we assumed** (if shown), the **Sources:** line, and the note
*"Estimates only, not medical advice."*

## Step 4: Create a profile

**Click** **Profiles** in the top menu (or **Set up a profile** on the result). The wizard opens:
*"Hi there! Let's set up your profile."*

These example values make the next step show both kinds of warning:

| Step | What to enter |
|---|---|
| 1 About | Nickname `Me`, Age `30` → **Next** |
| 2 Your body | Sex: any, Height (cm) `170`, Weight (kg) `75`, Activity level **Lightly active** → **Next** |
| 3 Any health conditions? | **High blood pressure** → **Next** |
| 4 Allergies & diet | Allergies: **Dairy / lactose**. Diet: **Vegetarian** → **Next** |
| 5 Your goals | Main weight goal: **Lose weight**. Also interested in: **Eat healthier** → **Review** |
| 6 Review your profile | Check it, then **Save profile** |

On step 2, a green box with your **BMI** and **BMR** appears as you type.

Daily calorie and nutrient targets are calculated by standard formulas in Python, not by the AI.
The profile is stored **only in this browser**. When you analyze a meal, the health details are
sent with that one request and not stored on the server. The nickname is never sent.

After saving, the app goes straight to **Analyze a meal**. You'll see:

- *"Analyzing for you"* at the top, and **Your daily targets** (Calories, Protein, Carbs, Fat,
  Fiber, Sodium) at the bottom.
- A **For: Me** button in the header. You can add up to 10 people (for example family members)
  and switch between them here.

## Step 5: A personalised analysis

**Click** **Choose a meal photo** and pick your mixed dish with meat (for example chicken
biryani).

In **Anything we should know?**, type:

```
Is this okay for my dinner tonight?
```

**Click** **Analyze meal**.

**What you'll see:**

1. **An amber diet warning**, for example *"Not vegetarian: Contains meat"*, *"In: Chicken
   biryani"*. This comes from keyword rules in Python, not the AI, so it's predictable.
2. **The source badge on a mixed dish** is often a blue **Web · N sources** badge, with links.
   USDA doesn't really cover dishes like biryani, so for mixed dishes the app searches trusted
   nutrition websites. If the sources disagree, it shows a range (*"Sources differ, range
   shown"*) instead of pretending to be exact.
3. **The 💡 advice line** and, below it, the **💬 answer** to your question, under *"Your note:"*.
   This is the only part the AI writes. It's limited to two short sentences, and Python checks it
   before it's shown: no medicines, no diagnoses, no "this is safe for your allergy" claims.
4. **% of daily needs:** each tile shows *"% daily"*, and the total says *"% of your daily
   calories"*. Anything over 100% of a limit turns amber.

If a side item appears under **Maybe not part of this meal**, it isn't counted unless you say you
ate it.

### Now trigger the allergy alert

1. Click **+ Add item**. Type `raita` in **Food name**, `100` in **Grams**, and click **Add**.
2. The new item shows *"Looking up…"*, then gets its nutrition.
3. About 1.5 seconds after you stop editing, the advice shows *"Updating advice…"*, and a **red
   alert** appears at the top: *"Allergen alert: Dairy / lactose"*, *"May be in: Raita"*.

The profile says dairy allergy, and raita is a yogurt dish. The rules include a list of dairy
words, including South Asian ones like dahi, paneer and ghee. Rules always win: the AI can add
"may contain" warnings, but it can never remove one.

## Step 6 (optional): Try a photo straight from your phone

**Click** **Analyze another photo** and choose a photo taken on a phone.

The server checks the real file content rather than the file name, and accepts JPG, PNG, HEIC,
WEBP and AVIF. It shrinks the photo before sending it to the AI, strips hidden data like GPS
location, and never stores the photo. If the meal contains dairy (for example paneer or cheese),
the same profile shows the red **Dairy / lactose** alert again.

## Step 7: About & privacy

**Click** **About** in the top menu. You'll see:

- **How it works:** four steps, including *"When sources disagree, we show you a range instead
  of pretending to be exact."*
- **Your privacy:** profiles stay in the browser, photos are processed and discarded.
- The amber **Important** box: estimates only, not medical advice.

## How it works (for the curious)

What one analysis does:

1. **Recognise:** OpenAI's vision model names each food and estimates grams. It doesn't produce
   the nutrition numbers.
2. **Look up each food, in parallel, stopping at the first answer:**
   1. The app's own **saved food table** (free and instant).
   2. **USDA FoodData Central**, where a small AI step picks the right USDA entry. This is skipped
      for mixed dishes like biryani.
   3. **Trusted websites** through OpenAI web search, only from an allowlist (USDA, UK and Indian
      government food tables, Nutritionix, Open Food Facts and others). Tavily search is built in
      as an optional second source, switched off by default.
   4. If all of those fail, an **AI estimate**, clearly marked with an amber **AI estimate** badge
      and *"Treat as a rough guess."* It's never saved as trusted data.
3. **Add up** the portions in Python.
4. **Personalise:** targets from formulas, allergen and diet warnings from rules, and one short
   advice line from the AI, checked by guardrails.

**How it avoids made-up numbers:** before a number from a website is used, it must pass five
checks: the site is on the allowlist, the calories and protein actually appear in the page text,
per-serving values are converted to per 100 g, protein×4 + carbs×4 + fat×9 roughly matches the
calories, and the values are physically possible. AI estimates must pass the same sanity checks,
or they're thrown away.

Results are saved in the food table, so a dish the app has looked up once is faster the next
time.

## Good to know

- Results vary slightly between runs because AI recognition isn't identical every time.
- To reset when you're done: **Profiles** → **Delete** on each profile, or just close the
  Incognito window.
