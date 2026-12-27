(function () {
  var root = document.getElementById("sample-quiz");
  if (!root) return;

  root.querySelectorAll(".sample-question").forEach(function (card) {
    var answer = (card.getAttribute("data-answer") || "").toUpperCase();
    var explanation = card.getAttribute("data-explanation") || "";
    var feedback = card.querySelector(".sample-feedback");
    var buttons = card.querySelectorAll(".sample-option");
    var answered = false;

    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        if (answered) return;
        answered = true;
        var choice = (button.getAttribute("data-choice") || "").toUpperCase();
        buttons.forEach(function (other) {
          other.disabled = true;
          var key = (other.getAttribute("data-choice") || "").toUpperCase();
          if (key === answer) other.classList.add("is-correct");
        });
        if (choice === answer) {
          button.classList.add("is-correct");
          if (feedback) {
            feedback.hidden = false;
            feedback.className = "sample-feedback is-correct";
            feedback.textContent = "Correct. " + explanation;
          }
        } else {
          button.classList.add("is-incorrect");
          if (feedback) {
            feedback.hidden = false;
            feedback.className = "sample-feedback is-incorrect";
            feedback.textContent = "Not quite. " + explanation;
          }
        }
      });
    });
  });
})();
