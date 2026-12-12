from tools.text_clean import clean_page_text

PAGE = """[![SaaS Price Hub](/assets/logo.png)SaaS Price Hub](/)
[SaaS](/tools)[Compare](/compare)[Tracker](/tracker)[Subscribe](/newsletter)
Skip to content
We use cookies to improve your experience.
## Heap pricing 2026
Heap's Pro plan costs $100/mo for 10K sessions.
Heap's Pro plan costs $100/mo for 10K sessions.
[Pricing](/pricing)
Heap is a product analytics platform that tracks every user interaction automatically.
Sign up
© 2026 Heap Inc. All rights reserved.
[Privacy Policy](/privacy) [Terms](/terms) [Contact](/contact)
Free plan
"""


def test_nav_logos_and_footers_go_but_facts_and_headings_stay():
    out = clean_page_text(PAGE)
    assert out.splitlines() == ["## Heap pricing 2026", "Heap's Pro plan costs $100/mo for 10K sessions.",
                                "Heap is a product analytics platform that tracks every user interaction automatically.",
                                "Free plan"]


def test_link_text_inside_a_real_sentence_is_kept_without_the_url():
    s = "See the [Pro plan](https://x.example/pro) for $100 per month and [Team](/team) for $200 per month."
    assert clean_page_text(s) == "See the Pro plan for $100 per month and Team for $200 per month."


def test_never_drops_a_number_even_in_a_short_furniture_looking_line():
    assert clean_page_text("Log in from $9") == "Log in from $9"
    assert clean_page_text("") == "" and clean_page_text("\n\n") == ""
