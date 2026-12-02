"""The dunning e-mails escape what they are given.

Up to 1.1.0 workers/dunning_emails.py rendered its HTML templates with jinja2's
autoescape off (CodeQL py/jinja2/autoescape-false), and the recipient's full
name is whatever the person typed into their profile: markup in it went into the
e-mail as markup. The module belongs to the optional billing code and is not
wired in this release (it reads through exec_sql, which db/ does not define);
the templates escape anyway.
"""
from workers import dunning_emails

NAME = '<a href="https://phish.example">Update your card</a><img src=x onerror=alert(1)>'


def test_a_name_with_markup_is_escaped_in_every_template():
    for template in dunning_emails.TEMPLATE_DIR.glob("*.html"):
        html = dunning_emails.template_env.get_template(template.name).render(
            full_name=NAME, plan_name="Team", amount_due="1.00", last4="4242",
            billing_date="December 2, 2026", dashboard_url="http://localhost:3000",
            support_email="support@example.com",
        )
        assert NAME not in html, template.name
        assert "&lt;img src=x onerror=alert(1)&gt;" in html or "full_name" not in template.read_text(), template.name
        assert "<img src=x" not in html, template.name
