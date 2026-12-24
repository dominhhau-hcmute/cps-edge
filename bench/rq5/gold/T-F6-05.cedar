permit (
  principal in Role::"customer",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 600 && context.minute < 960 };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" };
