permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "off" && context.onCall };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.dayType == "off" && context.atHome };
