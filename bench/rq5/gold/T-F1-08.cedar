permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 480 && context.minute < 720 };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 780 && context.minute < 1020 };
