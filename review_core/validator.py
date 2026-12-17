CATEGORIES = ("【功能】", "【格式】", "【注释】")


def validate_comments(result: dict, allowed_positions: list) -> list:
    """Validate LLM review comments before publishing."""

    if not isinstance(result, dict):
        raise TypeError("Review result must be an object")

    if set(result.keys()) != {"comments"}:
        raise ValueError("Unexpected output fields")

    comments = result["comments"]

    if not isinstance(comments, list):
        raise TypeError("comments must be a list")

    allowed = {(p["path"], p["line"], p["side"]) for p in allowed_positions}

    validated = []
    seen = set()

    for comment in comments:
        if not isinstance(comment, dict):
            raise TypeError("Invalid comment object")

        if set(comment.keys()) != {"path", "line", "side", "body"}:
            raise ValueError("Invalid comment fields")

        path = comment["path"]
        line = comment["line"]
        side = comment["side"]
        body = comment["body"]

        if not isinstance(path, str):
            raise TypeError("Invalid path")

        if type(line) is not int or line <= 0:
            raise ValueError("Invalid line")

        if side != "RIGHT":
            raise ValueError("Invalid side")

        if not isinstance(body, str) or not body.strip():
            raise ValueError("Invalid comment body")

        if not any(
            body.startswith(tag) and body[len(tag) :].strip() for tag in CATEGORIES
        ):
            raise ValueError("Expected a category and a non-empty review")

        position = (path, line, side)

        if position not in allowed:
            raise ValueError(f"Comment position not allowed: {position}")

        key = (position, body.strip())
        if key in seen:
            continue
        seen.add(key)
        validated.append(comment)

    return validated
