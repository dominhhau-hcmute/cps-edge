permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute >= 450 && context.minute < 990 };
