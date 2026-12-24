permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 720 && context.minute < 780 && (context.accessMinute >= 780 || context.accessMinute < 0) };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute < 720 };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 780 || context.minute < 0 };
