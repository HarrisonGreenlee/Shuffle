from rules_registry import register_rule

# Examples of external rules.

# First, define a hash function. All arrivals that emit the same hash value
# will be considered interchangeable. Rules receive a RuleContext containing
# the arrival datetime and the metadata dict from the input row.
def same_hour(ctx):
    # Return an int 0..23.
    return ctx.datetime.hour

# Next, register the function with a name and description so it can appear in the GUI.
register_rule(
    "Shuffle by Hour",
    same_hour,
    "Only shuffle among arrivals that occurred in the same hour-of-day (0..23)."
)

# Metadata can be queried directly. A missing required key raises KeyError and
# is reported as a malformed/incompatible input row when the rule is evaluated.
def same_drg(ctx):
    return ctx.metadata["DRG"]

register_rule(
    "Shuffle by DRG",
    same_drg,
    "Only shuffle among arrivals with the same Diagnosis-Related Group (DRG) code."
)

# Add more rules here:
