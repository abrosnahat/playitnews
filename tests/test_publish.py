from services.publish import PlatformResult, VALID_PLATFORMS, summary


def test_summary_marks_success_and_failure():
    results = [
        PlatformResult("instagram", True, "Media ID: 1"),
        PlatformResult("youtube-ru", False, "quota"),
    ]
    assert summary(results) == "✅ Instagram EN: Media ID: 1 | ❌ YouTube RU: quota"
    assert [r.key for r in results if r.ok] == ["instagram"]


def test_summary_empty():
    assert summary([]) == "No platforms configured"


def test_valid_platforms_include_bulk_and_single():
    assert {"instagram", "threads-ru", "all", "all-combined"} <= VALID_PLATFORMS
