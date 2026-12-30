// Screenshots are wider than the page column, so selecting one opens it at full size.
document.addEventListener("click", (event) => {
  if (event.target.matches("article img")) window.open(event.target.src, "_blank", "noopener")
})
