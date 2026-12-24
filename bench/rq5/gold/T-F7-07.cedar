permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { (context.minute >= 1320 || context.minute < 360) && (context.accessMinute >= 1320 || context.accessMinute < 360) };

forbid (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 480 && context.minute < 1020 };
