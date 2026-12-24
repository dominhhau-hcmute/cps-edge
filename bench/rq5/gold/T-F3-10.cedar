permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 480 && context.minute < 600 };

forbid (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 600 && context.minute < 615 };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 615 && context.minute < 900 };

forbid (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 900 && context.minute < 915 };

permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when { context.dayType == "work" && context.minute >= 915 && context.minute < 1020 };
