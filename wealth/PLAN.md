# READ FIRST (owner instructions, Dec 18, 2026) — these override older rules in the task prompt
- AUTO-POSTING (updated Dec 19): Buffer is the auto-poster. Use the Buffer connector labelled "THE WEALTHY EMPIRE" (creatorwealthy12@gmail.com, org 6b26ed5a6550db18d44563d6), TikTok channel thewealthyempire12 id 6b26f006b77058c0402a8a2b. Free plan holds max 10 scheduled posts: keep it topped up to 10. Per post: upload_asset each of the 8 raw.githubusercontent slide URLs, then create_post schedulingType automatic, mode customScheduled, dueAt = slot time (-08:00), text = caption.txt, metadata.tiktok.title = q + " " + a. Any slot also in Metricool must be set draft true there so it never posts twice. Slots beyond Buffer's 10 stay in Metricool as notify posts (autoPublish false).
- PUBLISHING (updated Dec 19): schedule every post with autoPublish FALSE and tiktokData.autoAddMusic FALSE. Metricool then sends the owner a phone notification at each slot and he posts it in TikTok with a sound from his saved sounds (no API can pick saved sounds). Also: Metricool's Free plan publishes only 20 posts per calendar month; auto-publish posts fail with "You have reached your Metricool account limit" once it is used up.
- Hooks: do NOT use "Are you serious about ...?" / "Then learn ...". Use the curiosity hook rules below (slide 1 never reveals the lesson).
- Every carousel: relatable everyday purchase/app/brand, 3D images on every slide (hook_img + visuals), no emoji glyphs, hashtags from the three groups below.
- Render at most 3 carousels in parallel (memory). Check a contact sheet before pushing.
- Goal: grow followers (target 1,000). If Metricool analytics are available, note which hooks performed best and do more of those.

# Wealth account plan (Dec 4–31, 2026)
Posts 1-9 (Dec 4-6) are done = content.json carousels 1-9.
Times (America/Los_Angeles): weekdays 07:30 / 13:00 / 18:30; weekends + Dec 25: 09:30 / 13:30 / 18:30.
Pillars: P1 how the wealthy think · P2 business & side hustles · P3 money rules · P4 psychology of selling · P5 case studies.
Hook (slide 1, updated Dec 18): curiosity hook that does NOT reveal the lesson or topic label. Name an everyday thing and open a loop: "Look how the combo makes you want more." / "That free trial you just started? Look closer." / "Never lend family money before you read this." a = short tease, never the answer ("Watch slide 3", "It was never free", "Guess what it was"). No pillar label on slide 1. True claims only, no invented personal stories. q + " " + a <= 90 chars (TikTok title). Never repeat a hook.
Relatable (updated Dec 18): every carousel ties the lesson to something viewers buy or use daily (cart, combo meal, free trial, phone upgrade, gift card, Spotify Wrapped, gym, delivery apps, streaming). Hook names the everyday thing.
Visuals (updated Dec 18): every idea slide gets a diagram via "visuals" (5 specs, one per slide). Types: vs {left:[label,value],right:[label,value]}, receipt {title,rows,total}, flow {steps}, check {items:[[bool,text]]}, big {text,sub}, split {parts:[[label,n]]}, timeline {events:[[year,text]]}, notify {time,cards:[[app,msg]]}, cal {title,days,start,hi,mark,note}. Illustrative numbers get the EXAMPLE tag (receipt/split default on; set "example": true on vs/big when numbers are made up). Never present example numbers as real stats.
Images (updated Dec 18): people learn from pictures. Every carousel gets "hook_img" (1-2 names) and every visual an image: "img" hero (1-3 names) on big/check/receipt/split, or a 3rd element on vs left/right, [text, img] flow steps, [year, text, img] timeline events. Names = files in img/ (Microsoft Fluent 3D, MIT). Never draw brand logos; use a generic object (TV, headphones, disc).
Research notes (Virlo, 38k slideshows, Aug-Nov 2026; correlations only): 7+ slides beat fewer; 1-20 words per slide beat text-heavy; real images/screenshots beat plain text; comparison and shock/relatable openers beat tutorial promises. Final slide: "Serious about money? Follow to learn more."
Design (updated Dec 18): modern premium layout, no emoji glyphs; 3D object images instead. Top bar = profile picture (profile.jpg if present, else gold WE monogram) + brand name, no page numbers. Bold gold arrow, no "SWIPE" text.

| Date | Morning | Afternoon | Evening |
|---|---|---|---|
| Mon 12/7 | P3 Emergency fund before investing | P5 McDonald's isn't really a burger business [McD 1/2] | P1 How two people spend the same raise |
| Tue 12/8 | P2 Why most side hustles fail in month one | P5 How McDonald's earns from franchisees [McD 2/2] | P4 Why free shipping makes you spend more |
| Wed 12/9 | P1 Assets vs paychecks | P3 Lifestyle creep | P4 Holiday sales are designed to make you spend [Holiday 1/3] |
| Thu 12/10 | P2 How to price a service when starting | P5 How Starbucks gets paid before you order | P4 Buy now, pay later: what it really costs [Holiday 2/3] |
| Fri 12/11 | P3 Credit card interest compounds against you | P1 The wealthy know their numbers | P4 Holiday spending without January regret [Holiday 3/3] |
| Sat 12/12 | P3 Compound interest explained [Compound 1/3] | P2 How reselling actually works | P5 How Trader Joe's sells mostly its own brand |
| Sun 12/13 | P3 Rule of 72 [Compound 2/3] | P1 Wealth is what you don't see | P4 Why you trust 5-star reviews |
| Mon 12/14 | P3 Starting early beats starting big [Compound 3/3] | P2 Freelancing your 9-to-5 skills | P1 Looking rich vs building wealth |
| Tue 12/15 | P1 How to start negotiating | P2 Side hustles, honestly: what nobody says [Hustle 1/3] | P5 How Amazon Prime keeps you buying |
| Wed 12/16 | P3 Index funds without jargon | P2 Side hustles, honestly: digital products [Hustle 2/3] | P4 Why "Most popular" badges work |
| Thu 12/17 | P1 Cheap vs frugal | P2 Side hustles, honestly: service businesses [Hustle 3/3] | P4 The decoy option: why the middle price wins |
| Fri 12/18 | P3 50/30/20 budget and when it doesn't fit | P1 Why the wealthy think in decades | P5 Costco makes money before you buy [Costco 1/2] |
| Sat 12/19 | P2 Test a business idea for under $100 | P4 Why gift cards are great for stores | P5 Why Costco keeps prices low [Costco 2/2] |
| Sun 12/20 | P1 Money habits to drop before 2027 | P3 Net worth beats salary | P4 Why checkout lines are full of candy |
| Mon 12/21 | P3 Sinking funds | P4 Why luxury stores show the priciest item first [Pricing 1/3] | P1 Think like an owner |
| Tue 12/22 | P1 Why the wealthy delay gratification | P4 Bundles: buy more, save more [Pricing 2/3] | P2 Hobby into income, honestly |
| Wed 12/23 | P3 Talking about money with family | P4 Why companies love subscriptions [Pricing 3/3] | P5 Netflix started by mailing DVDs [Netflix 1/2] |
| Thu 12/24 | P1 The richest habit is knowing enough | P2 Skills you can sell in 2027 | P5 How Netflix changed its business twice [Netflix 2/2] |
| Fri 12/25 | P1 One money lesson to keep this Christmas | P4 Why after-Christmas sales hook you | P3 What to do with holiday cash gifts |
| Sat 12/26 | P3 Year-end reset: where did it go [Reset 1/3] | P4 Return policies are a sales tactic | P1 Review your year like a CEO |
| Sun 12/27 | P3 Audit your subscriptions [Reset 2/3] | P2 3 businesses to start in January | P5 How Spotify makes money |
| Mon 12/28 | P3 Set up your 2027 money system [Reset 3/3] | P1 Resolutions fail, systems don't | P4 Why gyms sell most memberships in January |
| Tue 12/29 | P2 30-day plan to start a side hustle | P3 Investing basics before your first dollar | P1 New Year wealth plan: pick one number [NY 1/3] |
| Wed 12/30 | P4 How brands sell you your resolutions | P5 Apple sells an ecosystem, not a phone | P1 Build habits that compound [NY 2/3] |
| Thu 12/31 | P3 Last day of the year: one money move | P2 Your skills are an asset | P1 Your 2027 money rules [NY 3/3] |

Verify before writing: McDonald's real-estate/rent model, Costco membership fees, Starbucks prepaid balances, Trader Joe's private-label share, Prime buying behavior, 50/30/20 origin, January gym sign-ups, Spotify/Apple/Netflix facts. Frame store-design claims as "designed to", never invent statistics.

Hashtags (updated Dec 18, from the owner): 4-6 per post, 1-2 from each group, rotated so no two posts use the same set.
- Core niche: #entrepreneur #entrepreneurship #smallbusiness #smallbusinesstok #startup #businesstips
- Trend-adjacent: #investing #sidehustle #behindthescenes #solopreneur #AItools
- Reach: #fyp #foryou
