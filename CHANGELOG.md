# CHANGELOG


## v0.2.3 (2026-12-17)

### Bug Fixes

- Link OpenGL through libGL on Linux instead of libOpenGL and libGLX
  ([`d2448c8`](https://github.com/bec-project/bec_binding_tools/commit/d2448c808d2279a1567fe6ead79999f136f041c0))

- Point shiboken 6.10 at clang's built-in headers in the manylinux image
  ([`eb61e53`](https://github.com/bec-project/bec_binding_tools/commit/eb61e534ffa9579d3da508177412a4bf539e95dc))


## v0.2.2 (2026-12-17)

### Bug Fixes

- Link with --as-needed so Linux wheels need no unused GL libraries
  ([`4620f35`](https://github.com/bec-project/bec_binding_tools/commit/4620f3560df9a53a80c8c8e7672f0570d131caeb))


## v0.2.1 (2026-12-17)

### Bug Fixes

- Check out private submodules with a token the caller passes
  ([`d7bd179`](https://github.com/bec-project/bec_binding_tools/commit/d7bd17908d2435d615935e03fb233191d02d836c))


## v0.2.0 (2026-12-17)

### Bug Fixes

- Run aqt by its executable name in the manylinux image
  ([`9de1949`](https://github.com/bec-project/bec_binding_tools/commit/9de1949ae65d762c32a6b5c41021e97c851c0cb3))

### Continuous Integration

- Install the xcb platform libraries for tests under Xvfb
  ([`c2c6cdf`](https://github.com/bec-project/bec_binding_tools/commit/c2c6cdf0f4c6ec016e81fa437ba69086aabdd319))

- Make the binding workflows reusable and release the kit on tags
  ([`f008dc0`](https://github.com/bec-project/bec_binding_tools/commit/f008dc034c93803548d48fd9790d8e68de71045a))

- Release with semantic-release like the other BEC repositories
  ([`2962026`](https://github.com/bec-project/bec_binding_tools/commit/29620260f4a2094fd3bae0480f3ba083ab82a869))

### Documentation

- Describe the package and the reusable workflows
  ([`23a0d76`](https://github.com/bec-project/bec_binding_tools/commit/23a0d76d4d3069bb846eac664fd563fdc4784033))

### Features

- Build against a given kit wheel with BBT_KIT_WHEEL
  ([`99d70a9`](https://github.com/bec-project/bec_binding_tools/commit/99d70a9d7e61124c510a4fe74389ef588c3506d7))

- Ship the kit as the bec-binding-tools package
  ([`8959acf`](https://github.com/bec-project/bec_binding_tools/commit/8959acf99532e8aa2f67b054945e0f9bac5fab3c))


## v0.1.0 (2026-12-17)

### Continuous Integration

- Run the unit tests and build the example binding
  ([`0a06e24`](https://github.com/bec-project/bec_binding_tools/commit/0a06e24e4b119815f811d45fba4c000ab2e66dae))

### Documentation

- Add the readme
  ([`fc5b4d9`](https://github.com/bec-project/bec_binding_tools/commit/fc5b4d9206f982e12094b9791b25a739b13644ff))

### Features

- Add the PySide6 binding kit
  ([`886f1b5`](https://github.com/bec-project/bec_binding_tools/commit/886f1b50460a8d78cc29004f61225b579621bfe3))

### Testing

- Add unit tests and an example binding
  ([`4ceb9b7`](https://github.com/bec-project/bec_binding_tools/commit/4ceb9b7ac0a03c7439d5ff10e7c05f0558b0f6b6))
