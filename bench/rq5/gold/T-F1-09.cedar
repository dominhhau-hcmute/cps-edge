permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.minute < 600 };
