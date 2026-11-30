Spiderweb ships with internal templates, and there are a few quick rules for using them:

- expect that any part of any internal template can be overridden at will by the user
- expect that any template _must_ live inside the `_internal` directory
- expect that any template _must_ be prefixed with `_internal/` when included from an internal view
- any assets _must_ be inlined. Allowing the framework to silently load static files is a horrible idea, so I didn't implement it

Be liberal with the use of smaller partials and blocks, since they make it easier to override parts of the template.
