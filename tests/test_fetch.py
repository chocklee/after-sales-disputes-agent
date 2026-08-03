"""政策抓取工具测试：HTML 清洗、正文指纹（纯函数，不触网）。"""

from asda_rag.fetch import content_digest, extract_policy_text

SAMPLE_HTML = """
<html><head><title>Policy</title></head>
<body>
<header><nav><a>Menu</a></nav></header>
<main>
  <h1>Return Policy</h1>
  <p>Items that arrive damaged may be returned
     for a full refund within 30 days.</p>
  <script>var x = 1;</script>
</main>
<footer>Copyright</footer>
</body></html>
"""


def test_extract_policy_text_cleans_html():
    text = extract_policy_text(SAMPLE_HTML)
    assert "Return Policy" in text
    assert "full refund within 30 days" in text
    assert "Menu" not in text  # 导航剔除
    assert "Copyright" not in text  # footer 剔除
    assert "var x" not in text  # script 剔除


def test_extract_policy_text_empty_on_garbage():
    assert extract_policy_text("<html><body><script>a</script></body></html>") == ""


def test_content_digest_normalizes_whitespace():
    """同一正文不同换行/空格 → 相同指纹（版本比对稳定）。"""
    a = content_digest("Items that arrive damaged\n may be returned.")
    b = content_digest("Items that arrive damaged may be returned.")
    assert a == b


def test_content_digest_differs_on_change():
    a = content_digest("Return within 30 days.")
    b = content_digest("Return within 14 days.")
    assert a != b
