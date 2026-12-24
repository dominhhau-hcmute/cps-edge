permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 480 && context.minute < 1020 };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "off" && context.onCall };

forbid (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.atHome };
