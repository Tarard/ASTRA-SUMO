"""The calibration figures the page shows, from the manifest of a twin run."""


def station_fit(manifest: dict) -> dict:
    """Errors per count interval and GEH per hour at the stations the run was fitted to.

    GEH is read from ``per_hour`` for every manifest. Older ones also hold a GEH of scaled quarter hours under
    ``per_interval``; that is another measure, so a manifest without hours is an error and not a reason to use it.
    """
    card = manifest["stages"]["comparison"]["scorecards"]["fit"]
    interval, hours = card["per_interval"], card.get("per_hour", {})
    if "GEH_lt5_percent" not in hours:
        raise ValueError("the manifest has no GEH per hour (scorecards.fit.per_hour.GEH_lt5_percent)")
    return {"bins": interval["bins"], "MAE": interval["MAE"], "observed_mean": interval["observed_mean"],
            "hours": hours["bins"], "hours_GEH_lt5_percent": hours["GEH_lt5_percent"]}
