// Перетаскивание файлов на странице загрузки.
// Больше JS в проекте нет: страницы рендерятся на сервере.

const input = document.getElementById("file-input");
if (input) {
  const dropzone = document.getElementById("dropzone");
  const list = document.getElementById("file-list");
  const pick = document.getElementById("pick-files");

  const render = () => {
    list.innerHTML = "";
    for (const file of input.files) {
      const item = document.createElement("li");
      const size = (file.size / 1024 / 1024).toFixed(1);
      item.textContent = `${file.name} — ${size} МБ`;
      list.appendChild(item);
    }
  };

  pick?.addEventListener("click", () => input.click());
  input.addEventListener("change", render);

  for (const event of ["dragenter", "dragover"]) {
    dropzone.addEventListener(event, (e) => {
      e.preventDefault();
      dropzone.classList.add("over");
    });
  }
  for (const event of ["dragleave", "drop"]) {
    dropzone.addEventListener(event, (e) => {
      e.preventDefault();
      dropzone.classList.remove("over");
    });
  }
  dropzone.addEventListener("drop", (e) => {
    if (e.dataTransfer.files.length) {
      input.files = e.dataTransfer.files;
      render();
    }
  });
}
