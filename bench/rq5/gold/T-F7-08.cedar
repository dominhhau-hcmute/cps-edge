permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.accessMinute >= 420 && context.accessMinute < 1140 };

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.atHome };
