from pathlib import Path

import logic
import web_app
from tests.test_review_dashboard import _base_user, _login, _write_progress


ROOT = Path(__file__).resolve().parents[1]
BOOK_READER = (ROOT / "templates" / "book_reader.html").read_text(encoding="utf-8")
CLINICAL3D = (ROOT / "templates" / "clinical3d_quiz.html").read_text(encoding="utf-8")
FALLBACK_MSG = (
    "3D model couldn't load right now. Try refreshing the page, or use the text lesson and quiz instead."
)
IFRAME_TITLE = 'title="Interactive 3D anatomy model"'


def _client():
    web_app.app.config["TESTING"] = True
    return web_app.app.test_client()


def _login_reader(tmp_path, monkeypatch):
    progress_file = tmp_path / "progress.json"
    user = _base_user(display_name="Reader")
    _write_progress(progress_file, "reader", user)
    monkeypatch.setattr(logic, "PROGRESS_FILE", str(progress_file))
    monkeypatch.setattr(web_app.logic, "PROGRESS_FILE", str(progress_file))
    client = _client()
    with client.session_transaction() as sess:
        sess["app_access_granted"] = True
    _login(client, username="reader")
    return client


def test_chapter_3d_content_is_source_of_truth():
    assert logic.CHAPTER_3D_CONTENT == {1, 7, 8, 11}
    assert 2 not in logic.CHAPTER_3D_CONTENT


def test_book_reader_3d_view_button_follows_chapter_3d_content(tmp_path, monkeypatch):
    client = _login_reader(tmp_path, monkeypatch)

    chapter_two = client.get("/book/2")
    html_two = chapter_two.get_data(as_text=True)
    assert chapter_two.status_code == 200
    assert "3D View" not in html_two
    assert 'id="model3d-overlay"' not in html_two

    for ch_num in (1, 7, 8, 11):
        response = client.get(f"/book/{ch_num}")
        html = response.get_data(as_text=True)
        assert response.status_code == 200, ch_num
        assert "3D View" in html, ch_num
        assert 'id="model3d-overlay"' in html, ch_num


def test_3d_iframes_have_accessible_titles():
    assert IFRAME_TITLE in BOOK_READER
    assert 'id="model3d-frame"' in BOOK_READER
    assert IFRAME_TITLE in CLINICAL3D
    assert 'id="cq-model-frame"' in CLINICAL3D


def test_book_reader_quiz_markers_use_number_only_titles():
    quiz_sync = BOOK_READER.split("function _m3dSyncQuizAnnotations", 1)[1]
    quiz_sync = quiz_sync.split("function _m3dSyncViewerAnnotations", 1)[0]
    assert "var annotTitle = entry.label;" in quiz_sync
    assert "entry.label + '. ' + entry.item.title" not in quiz_sync
    assert "Rectus Femoris" not in quiz_sync

    explore_sync = BOOK_READER.split("function _m3dCreateAnnotationAt", 1)[1]
    explore_sync = explore_sync.split("function _buildLessonList", 1)[0]
    assert "item.title" in explore_sync


def test_book_reader_mobile_3d_modal_stacks_vertically():
    assert "@media (max-width: 700px)" in BOOK_READER
    media = BOOK_READER.split("@media (max-width: 700px)", 1)[1]
    media = media.split("</style>", 1)[0]
    assert "flex-direction: column" in media
    assert "min-height: 260px" in media
    assert "width: 100%" in media
    assert "overflow-y: auto" in media


def test_3d_templates_include_load_fallback_message():
    assert FALLBACK_MSG in BOOK_READER
    assert FALLBACK_MSG in CLINICAL3D
    assert "typeof window.Sketchfab !== 'function'" in BOOK_READER
    assert "typeof window.Sketchfab !== 'function'" in CLINICAL3D
    assert "s.onerror" in BOOK_READER
    assert "_cqSketchfabScriptFailed" in CLINICAL3D
    close_css = BOOK_READER.split(".model3d-close {", 1)[1].split("}", 1)[0]
    fallback_css = BOOK_READER.split(".model3d-fallback {", 1)[1].split("}", 1)[0]
    close_z = int(close_css.split("z-index:", 1)[1].split(";", 1)[0].strip())
    fallback_z = int(fallback_css.split("z-index:", 1)[1].split(";", 1)[0].strip())
    assert close_z > fallback_z
