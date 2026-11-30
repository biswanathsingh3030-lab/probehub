import base64

from hub.paste import classify

PAYLOAD_KEYS = {"kind", "mime", "bytes", "filename", "encoding"}


def test_plain_text_utf8():
    cat, payload, content = classify(b"hello world", "text/plain", "a.txt")
    assert cat == "paste.text"
    assert content == "hello world"
    assert payload == {
        "kind": "text",
        "mime": "text/plain",
        "bytes": 11,
        "filename": "a.txt",
        "encoding": "utf-8",
    }


def test_text_preserves_crlf_unicode_and_bom():
    body = "﻿line1\r\nnaïve 日本語 🎉\r\n".encode("utf-8")
    cat, payload, content = classify(body, "text/plain", None)
    assert cat == "paste.text"
    assert content == "﻿line1\r\nnaïve 日本語 🎉\r\n"
    assert payload["bytes"] == len(body)


def test_json_object():
    cat, payload, content = classify(b'{"a": 1}', "application/json", None)
    assert cat == "paste.json"
    assert payload["kind"] == "json"
    assert payload["encoding"] == "utf-8"
    assert content == '{"a": 1}'


def test_json_array_with_surrounding_whitespace_kept_verbatim():
    body = b'  \n[1, 2, 3]\r\n'
    cat, payload, content = classify(body, "application/json", None)
    assert cat == "paste.json"
    assert content == '  \n[1, 2, 3]\r\n'


def test_invalid_json_stays_text():
    cat, payload, content = classify(b"{not json", "application/json", None)
    assert cat == "paste.text"
    assert payload["kind"] == "text"
    assert content == "{not json"


def test_bare_json_number_stays_text():
    cat, payload, content = classify(b"42", "application/json", None)
    assert cat == "paste.text"
    assert content == "42"


def test_json_detected_under_text_plain_mime():
    cat, payload, content = classify(b'{"x": [1]}', "text/plain", None)
    assert cat == "paste.json"
    assert payload["mime"] == "text/plain"
    assert content == '{"x": [1]}'


def test_plus_json_and_xml_mimes_are_textual():
    cat, _, _ = classify(b"[]", "application/vnd.api+json", None)
    assert cat == "paste.json"
    cat, payload, content = classify(b"<a/>", "image/svg+xml", None)
    assert cat == "paste.image"  # rule 1 wins over textual detection
    cat, payload, content = classify(b"<a/>", "application/xml", None)
    assert cat == "paste.text"
    assert content == "<a/>"


def test_png_bytes_round_trip_via_base64():
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + bytes(range(256))
    cat, payload, content = classify(png, "image/png", "pic.png")
    assert cat == "paste.image"
    assert isinstance(content, str)
    assert content.isascii()
    assert base64.b64decode(content) == png
    assert payload == {
        "kind": "image",
        "mime": "image/png",
        "bytes": len(png),
        "filename": "pic.png",
        "encoding": "base64",
    }


def test_svg_is_image_with_base64_content():
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"
    cat, payload, content = classify(svg, "image/svg+xml", "x.svg")
    assert cat == "paste.image"
    assert payload["kind"] == "image"
    assert payload["encoding"] == "base64"
    assert base64.b64decode(content) == svg
    assert "<svg" not in content


def test_octet_stream_is_file():
    data = b"\x00\x01\x02binary"
    cat, payload, content = classify(data, "application/octet-stream", "d.bin")
    assert cat == "paste.file"
    assert payload["kind"] == "file"
    assert payload["encoding"] == "base64"
    assert base64.b64decode(content) == data


def test_text_mime_with_invalid_utf8_is_file():
    data = b"caf\xe9 not utf8"
    cat, payload, content = classify(data, "text/plain", None)
    assert cat == "paste.file"
    assert payload["kind"] == "file"
    assert payload["encoding"] == "base64"
    assert base64.b64decode(content) == data


def test_text_with_nul_byte_is_file():
    data = b"hello\x00world"
    cat, payload, content = classify(data, "text/plain", None)
    assert cat == "paste.file"
    assert payload["encoding"] == "base64"
    assert base64.b64decode(content) == data


def test_json_with_nul_byte_is_file():
    cat, payload, _ = classify(b'{"a":\x00}', "application/json", None)
    assert cat == "paste.file"


def test_empty_mime_defaults_to_octet_stream_file():
    cat, payload, content = classify(b"abc", "", None)
    assert cat == "paste.file"
    assert payload["mime"] == "application/octet-stream"


def test_charset_parameter_stripped():
    cat, payload, content = classify(b"hi", "text/plain; charset=utf-8", None)
    assert cat == "paste.text"
    assert payload["mime"] == "text/plain"
    assert content == "hi"


def test_uppercase_mime_lowercased():
    cat, payload, _ = classify(b"hi", "TEXT/Plain; Charset=UTF-8", None)
    assert cat == "paste.text"
    assert payload["mime"] == "text/plain"

    cat, payload, _ = classify(b"\x89PNG", "IMAGE/PNG", None)
    assert cat == "paste.image"
    assert payload["mime"] == "image/png"


def test_deeply_nested_brackets_do_not_crash():
    body = ("[" * 100000 + "]" * 100000).encode()
    cat, payload, content = classify(body, "application/json", None)
    assert cat == "paste.text"  # RecursionError is caught and falls back to text
    assert content == ("[" * 100000 + "]" * 100000)
    assert payload["bytes"] == 200000


def test_empty_filename_becomes_none():
    _, payload, _ = classify(b"x", "text/plain", "")
    assert payload["filename"] is None


def test_nul_in_filename_is_stripped():
    _, payload, _ = classify(b"x", "text/plain", "a\x00b.txt")
    assert payload["filename"] == "ab.txt"


def test_filename_only_nul_becomes_none():
    _, payload, _ = classify(b"x", "text/plain", "\x00")
    assert payload["filename"] is None


def test_nul_in_mime_is_cleaned():
    cat, payload, _ = classify(b"hi", "text/pl\x00ain; charset=utf-8", None)
    assert payload["mime"] == "text/plain"
    assert cat == "paste.text"

    cat, payload, _ = classify(b"abc", "\x00", None)
    assert payload["mime"] == "application/octet-stream"
    assert cat == "paste.file"


def test_no_payload_string_contains_nul():
    _, payload, _ = classify(b"x", "te\x00xt/pl\x00ain", "\x00a\x00")
    for value in payload.values():
        if isinstance(value, str):
            assert "\x00" not in value
    assert payload["filename"] == "a"


def test_payload_keys_exact_and_content_not_in_payload():
    _, payload, content = classify(b"secret-body", "text/plain", "n.txt")
    assert set(payload.keys()) == PAYLOAD_KEYS
    assert "secret-body" not in payload.values()
    assert content not in payload.values()
