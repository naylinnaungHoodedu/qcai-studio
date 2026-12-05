"""Evaluate a development fixture. The result contains no subject identity and uses no storage."""


def cohort_observation(environment: str, setting: str, fixture: str | None) -> dict:
    if not isinstance(environment, str) or not environment or setting not in ("on", "off"):
        raise ValueError("invalid cohort environment or setting")
    if fixture not in (None, "opted-in", "declined"):
        raise ValueError("unknown synthetic cohort fixture")
    if environment != "development":
        return {"setting": setting, "fixture": None, "product_opt_in": False, "disposition": "held", "reason": "H10, D-27"}
    if setting == "off":
        return {"setting": "off", "fixture": None, "product_opt_in": False, "disposition": "held", "reason": "cohort disabled"}
    opted_in = fixture == "opted-in"
    return {"setting": "on", "fixture": fixture, "product_opt_in": opted_in,
            "disposition": "eligible" if opted_in else "held",
            "reason": "synthetic product opt-in" if opted_in else "no synthetic product opt-in"}
