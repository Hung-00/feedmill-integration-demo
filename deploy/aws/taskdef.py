"""Tạo input cho `aws ecs register-task-definition` từ một task definition đang có.

Đổi image và biến môi trường của container đầu tiên, bỏ các trường chỉ-đọc mà
`aws ecs describe-task-definition` trả về. Dùng bởi deploy/aws/lib.sh (release.sh).

    python taskdef.py current.json --image REPO:1.1.0 --set UNIT_ALIASES=BAO:BAG --set FAIL_HEALTHCHECK=false
    (--set NAME= với giá trị rỗng = xoá biến)
"""
import argparse
import copy
import json
import sys

READ_ONLY_FIELDS = {
    "taskDefinitionArn", "revision", "status", "requiresAttributes", "compatibilities",
    "registeredAt", "registeredBy", "deregisteredAt",
}


def render(task_definition: dict, image: str, env_changes: dict[str, str]) -> dict:
    td = {k: copy.deepcopy(v) for k, v in task_definition.items() if k not in READ_ONLY_FIELDS}
    container = td["containerDefinitions"][0]
    container["image"] = image
    env = {e["name"]: e["value"] for e in container.get("environment", [])}
    for name, value in env_changes.items():
        if value == "":
            env.pop(name, None)  # ECS không lưu biến rỗng → xoá hẳn cho rõ ràng
        else:
            env[name] = value
    container["environment"] = [{"name": k, "value": v} for k, v in sorted(env.items())]
    return td


def parse_set(pairs: list[str]) -> dict[str, str]:
    changes = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        if not sep or not name:
            raise SystemExit(f"--set cần dạng NAME=VALUE, nhận được: {pair!r}")
        changes[name] = value
    return changes


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("taskdef_json", help="output JSON của aws ecs describe-task-definition")
    parser.add_argument("--image", required=True)
    parser.add_argument("--set", dest="env", action="append", default=[], metavar="NAME=VALUE")
    args = parser.parse_args(argv)
    with open(args.taskdef_json, encoding="utf-8") as f:
        data = json.load(f)
    rendered = render(data.get("taskDefinition", data), args.image, parse_set(args.env))
    json.dump(rendered, sys.stdout, indent=2)  # ASCII-escaped: an toàn với stdout cp1252 trên Windows


if __name__ == "__main__":
    main()
