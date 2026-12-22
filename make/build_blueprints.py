"""Generate account-neutral Make scenario blueprints."""

import json
from pathlib import Path

HERE = Path(__file__).parent
API_VERSION = "202605"  # Select a currently supported version when configuring Make.
BASE_URL = "https://example.invalid/linkedin-mirror"
TOKEN = "REPLACE_WITH_MIRROR_TOKEN"


def module(number, app, version, name, parameters=None, mapper=None, filter=None):
    result = {
        "id": number,
        "module": app,
        "version": version,
        "parameters": parameters or {},
        "mapper": mapper or {},
        "metadata": {"designer": {"x": 300 * number, "y": 0, "name": name}},
    }
    if filter:
        result["filter"] = filter
    return result


def linkedin_batch(number, name, resource, ids, filter=None):
    return module(
        number,
        "linkedin:MakeAPICall",
        2,
        name,
        mapper={
            "url": f"/rest/{resource}",
            "method": "GET",
            "sendUnencodedQueryString": True,
            "qs": [{"key": "ids", "value": ids}],
            "headers": [
                {"key": "X-Restli-Protocol-Version", "value": "2.0.0"},
                {"key": "Linkedin-Version", "value": API_VERSION},
                {"key": "X-RestLi-Method", "value": "BATCH_GET"},
            ],
        },
        filter=filter,
    )


def stringify(number, expression, name="Serialize LinkedIn response"):
    return module(number, "json:TransformToJSON", 1, name, {"space": ""}, {"object": expression})


def send(number, name, endpoint, body):
    # Make's HTTP v3 action accepts a JSON string and returns parsed data as `data`.
    # Select the actual server and token only in the imported scenario.
    return module(
        number,
        "http:ActionSendData",
        3,
        name,
        {"handleErrors": True, "useNewZLibDeCompress": True},
        {
            "url": BASE_URL + endpoint,
            "method": "post",
            "bodyType": "raw",
            "contentType": "application/json",
            "data": body,
            "headers": [{"name": "Authorization", "value": "Bearer " + TOKEN}],
            "qs": [],
            "parseResponse": True,
            "timeout": 60,
            "gzip": True,
            "rejectUnauthorized": True,
            "followRedirect": False,
            "followAllRedirects": False,
            "shareCookies": False,
            "serializeUrl": False,
            "useQuerystring": False,
            "useMtls": False,
            "authUser": "",
            "authPass": "",
            "ca": "",
        },
    )


def supply_images(prepare_id, start):
    return [
        module(
            start,
            "builtin:BasicFeeder",
            1,
            "Iterate missing image batches",
            mapper={"array": f"{{{{{prepare_id}.data.image_batches}}}}"},
        ),
        linkedin_batch(start + 1, "Get image download URLs", "images", f"{{{{{start}.ids_query}}}}"),
        stringify(start + 2, f"{{{{{start + 1}.body}}}}"),
        send(start + 3, "Supply image download URLs", "/images", f"{{{{{start + 2}.json}}}}"),
    ]


def blueprint(name, flow):
    return {
        "name": name,
        "flow": flow,
        "metadata": {
            "instant": False,
            "version": 1,
            "scenario": {
                "roundtrips": 1,
                "maxErrors": 3,
                "autoCommit": True,
                "autoCommitTriggerLast": True,
                "sequential": True,
                "dataloss": False,
                "dlq": True,
                "confidential": False,
                "freshVariables": False,
            },
            "designer": {"orphans": []},
        },
    }


def main_bridge():
    return blueprint(
        "LinkedIn mirror - batch acquisition",
        [
            module(
                1,
                "linkedin:watchOrganizationPosts2",
                2,
                "Watch organization posts",
                {"limit": 20, "organization": "urn:li:organization:123456"},
            ),
            module(2, "builtin:BasicAggregator", 1, "Collect post URNs", {"feeder": 1}, {"id": "{{1.id}}"}),
            linkedin_batch(
                3,
                "Get full posts",
                "posts",
                'List({{replace(join(map(2.array; "id"); ","); ":"; "%3A")}})',
                {
                    "name": "Posts received",
                    "conditions": [[{"a": "{{length(2.array)}}", "o": "number:greater", "b": "0"}]],
                },
            ),
            stringify(4, "{{3.body}}"),
            stringify(5, '{{map(2.array; "id")}}'),
            send(
                6,
                "Queue posts and find missing images",
                "/prepare",
                '{"requested_ids":{{5.json}},"response":{{4.json}}}',
            ),
            *supply_images(6, 7),
        ],
    )


def recovery_bridge():
    return blueprint(
        "LinkedIn mirror - refresh pending image URLs",
        [
            send(1, "Find pending image downloads", "/prepare", '{"results":{}}'),
            *supply_images(1, 2),
        ],
    )


def fetch_bridge():
    return blueprint(
        "LinkedIn mirror - fetch requested posts",
        [
            send(1, "Find requested posts", "/prepare", '{"results":{}}'),
            module(
                2,
                "builtin:BasicFeeder",
                1,
                "Iterate requested post batches",
                mapper={"array": "{{1.data.post_batches}}"},
            ),
            linkedin_batch(3, "Get requested posts", "posts", "{{2.ids_query}}"),
            stringify(4, "{{3.body}}"),
            stringify(5, "{{2.ids}}", name="Serialize requested post IDs"),
            send(
                6,
                "Queue requested posts and find missing images",
                "/prepare",
                '{"requested_ids":{{5.json}},"response":{{4.json}}}',
            ),
            *supply_images(6, 7),
        ],
    )


if __name__ == "__main__":
    for filename, value in [
        ("acquisition.blueprint.json", main_bridge()),
        ("recovery.blueprint.json", recovery_bridge()),
        ("fetch.blueprint.json", fetch_bridge()),
    ]:
        (HERE / filename).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
