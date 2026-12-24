permit (
  principal in Role::"hr",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.atHome };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.dayType == "off" && context.onCall };
