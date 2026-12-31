# src/rhosocial/cms/models/impl/postgres/__init__.py
"""The CMS declarations for PostgreSQL, the one backend this release implements.

The directory holds the schema's PostgreSQL side, one module per table:

* ``documents``, ``blocks``, ``tags`` and the rest -- each table's declaration
  (columns, constraints, indexes) over the base in :mod:`~.ddl`;
* :mod:`~.schema` -- the whole schema as one ordered set, :class:`CmsSchema`;
* :mod:`~.migration` -- the provisioning order of the named queries;
* :mod:`~.queries` -- the named queries themselves, one statement each, which
  is what a deployment (or a test) resolves and renders.

A second vendor would be a sibling package (``models/impl/<vendor>``): this
directory never renders another vendor's SQL, and nothing outside it decides
which vendor is in use.
"""
