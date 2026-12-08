# Tree-sitter queries

The Rhai queries are local. The other queries and
[`treesitter_indent.lua`](../lua/exact_config/treesitter_indent.lua) come from
[`nvim-treesitter` at `5cb0114e`](https://github.com/nvim-treesitter/nvim-treesitter/tree/5cb0114e6242625db56dd6440e945ed1ece10bc7)
under the [Apache License 2.0](LICENSE.nvim-treesitter).

The vendored files cover highlights and injections for the parsers in
[`runtime-lock.json`](../runtime-lock.json) and indentation for Svelte and Nix.
Neovim supplies its bundled queries. Some files, such as `ecma`, are inherited
by other queries and do not need a parser of their own. When updating a parser
pin, check that Neovim can load its queries against the new grammar.
