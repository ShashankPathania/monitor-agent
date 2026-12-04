from html.parser import HTMLParser

from src.modules.gmail_notifier import ChangeNotification, GmailNotifier


class _HtmlInspector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.attributes = []
        self.start_tags = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attributes.extend(attrs)
        self.start_tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


def _notification() -> ChangeNotification:
    return ChangeNotification(
        url="http://127.0.0.1:9000/monitor-test.html",
        instruction="Monitor the price",
        change_score=33.33,
        threshold=1.0,
        added_lines=1,
        removed_lines=0,
        modified_lines=1,
        diff_summary="Price changed from $50 to $5.",
        timestamp="11/10/2026 16:11:42",
        elements_watched=["price"],
    )


def test_email_templates_are_in_english():
    notifier = GmailNotifier(
        sender_email="sender@example.com",
        recipient_email="recipient@example.com",
    )
    notification = _notification()

    html = notifier._create_html_template(notification)
    text = notifier._create_text_fallback(notification)

    for content in (html, text):
        assert "Monitored site" in content
        assert "Monitored elements" in content
        assert "Content change" in content
        assert "Alert threshold" in content
        assert "Change summary" in content or "CHANGE SUMMARY" in content
        assert "Detected on" in content
        assert "This alert was generated automatically" in content
        assert "Surveillance de sites web" not in content
        assert "Changement détecté" not in content
        assert "Éléments surveillés" not in content


def test_untrusted_notification_values_are_inert_html_text():
    notifier = GmailNotifier(
        sender_email="sender@example.com",
        recipient_email="recipient@example.com",
    )
    notification = _notification()
    hostile = '<script>alert("x")</script><img src=x onerror="alert(1)"> & "quoted"'
    notification.instruction = hostile
    notification.url = 'https://example.com/path?q=1&x="><img src=x onerror="alert(1)">'
    notification.elements_watched = [hostile]
    notification.metric_label = hostile
    notification.diff_summary = hostile
    notification.timestamp = hostile

    inspector = _HtmlInspector()
    inspector.feed(notifier._create_html_template(notification))

    assert "script" not in inspector.tags
    assert "img" not in inspector.tags
    assert not any(name and name.lower().startswith("on") for name, _ in inspector.attributes)
    assert hostile in "".join(inspector.text)
    links = [attrs for tag, attrs in inspector.start_tags if tag == "a"]
    assert len(links) == 1
    assert links[0]["href"].startswith("https://example.com/path?q=1&x=%22%3E%3Cimg")
    assert "<" not in links[0]["href"]
    assert '"' not in links[0]["href"]


def test_valid_monitored_url_remains_linked_and_encodes_query_ampersands():
    notifier = GmailNotifier(
        sender_email="sender@example.com",
        recipient_email="recipient@example.com",
    )
    notification = _notification()
    notification.url = "https://example.com/path?a=1&b=2"

    inspector = _HtmlInspector()
    inspector.feed(notifier._create_html_template(notification))

    links = [attrs for tag, attrs in inspector.start_tags if tag == "a"]
    assert len(links) == 1
    assert links[0]["href"] == notification.url


def test_only_http_and_https_monitored_urls_are_linked():
    notifier = GmailNotifier(
        sender_email="sender@example.com",
        recipient_email="recipient@example.com",
    )
    notification = _notification()
    notification.url = "javascript:alert(1)"

    inspector = _HtmlInspector()
    inspector.feed(notifier._create_html_template(notification))

    assert "a" not in inspector.tags
    assert "javascript:alert(1)" in "".join(inspector.text)
