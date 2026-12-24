permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 480 && context.minute < 1080 };

permit (
  principal in Role::"customer",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 480 && context.minute < 1080 };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.atHome };
