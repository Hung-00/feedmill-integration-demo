import importlib.util
from pathlib import Path

import pytest

TASKDEF_PY = Path(__file__).resolve().parents[1] / "deploy" / "aws" / "taskdef.py"
if not TASKDEF_PY.exists():  # image Docker không chứa thư mục deploy/
    pytest.skip("deploy/aws/taskdef.py không có trong môi trường này", allow_module_level=True)

spec = importlib.util.spec_from_file_location("taskdef", TASKDEF_PY)
taskdef = importlib.util.module_from_spec(spec)
spec.loader.exec_module(taskdef)

DESCRIBED = {
    "taskDefinitionArn": "arn:aws:ecs:ap-southeast-1:123:task-definition/app:3",
    "revision": 3,
    "status": "ACTIVE",
    "family": "app",
    "requiresAttributes": [{"name": "ecs.capability.secrets.ssm.environment-variables"}],
    "compatibilities": ["EC2", "FARGATE"],
    "registeredAt": "2026-12-09T10:00:00+07:00",
    "registeredBy": "arn:aws:iam::123:user/x",
    "cpu": "256",
    "containerDefinitions": [{
        "name": "integration",
        "image": "repo:1.0.0",
        "environment": [{"name": "UNIT_ALIASES", "value": "BAO:BAG"}, {"name": "POLL_INTERVAL", "value": "5"}],
        "secrets": [{"name": "DATABASE_URL", "valueFrom": "arn:aws:ssm:...:parameter/x"}],
    }],
}


def test_render_changes_image_and_env_and_drops_read_only_fields():
    out = taskdef.render(DESCRIBED, "repo:1.1.0", {"FAIL_HEALTHCHECK": "true", "UNIT_ALIASES": ""})
    assert not taskdef.READ_ONLY_FIELDS & out.keys()
    container = out["containerDefinitions"][0]
    assert container["image"] == "repo:1.1.0"
    assert container["environment"] == [{"name": "FAIL_HEALTHCHECK", "value": "true"},
                                        {"name": "POLL_INTERVAL", "value": "5"}]
    assert container["secrets"] == DESCRIBED["containerDefinitions"][0]["secrets"]  # secret giữ nguyên
    assert DESCRIBED["containerDefinitions"][0]["image"] == "repo:1.0.0"  # không sửa dữ liệu đầu vào


def test_parse_set_rejects_malformed_pairs():
    assert taskdef.parse_set(["A=1", "B=x=y", "C="]) == {"A": "1", "B": "x=y", "C": ""}
    with pytest.raises(SystemExit):
        taskdef.parse_set(["NO_EQUALS"])
