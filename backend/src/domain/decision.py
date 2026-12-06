"""Handoff criterion for 码头指示灯巡检异常筛选."""


RULE = {"metric": 'retained_fit_probability', "operator": '>=', "threshold": 0.01,
        "success_action": 'publish_indicator_recheck_manifest', "fallback_action": 'repeat_indicator_optical_calibration'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
