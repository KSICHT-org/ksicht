const path = require('path');
const webpack = require('webpack');
const BundleTracker = require('webpack-bundle-tracker');
const MiniCssExtractPlugin = require("mini-css-extract-plugin");
const TerserPlugin = require('terser-webpack-plugin');
const CssMinimizerPlugin = require("css-minimizer-webpack-plugin");
const { VueLoaderPlugin } = require('vue-loader');

module.exports = (env, argv) => {
    const prodMode = argv.mode === "production";

    return {
        context: __dirname,
        entry: {
            main: "./assets/js/index",
            island_scoring: "./assets/js/islands/scoring",
            island_submissions: "./assets/js/islands/submissions",
            island_upload: "./assets/js/islands/upload",
            island_school_selector: "./assets/js/islands/school_selector",
        },
        output: {
            path: path.resolve("./assets/bundles/"),
            filename: prodMode ? "[name]-[contenthash].js" : "[name].js",
            clean: true,
        },

        resolve: {
            extensions: ['.js', '.vue', '.json'],
            alias: {
                // FA v7 uses @use internally with $font-path: '../webfonts'.
                // css-loader can't resolve this relative to FA's SCSS source,
                // so we alias it to the actual package webfonts directory.
                '../webfonts': path.resolve(__dirname, 'node_modules/@fortawesome/fontawesome-free/webfonts'),
            },
        },

        optimization: {
            splitChunks: {
                chunks: 'all',
            },
            minimizer: prodMode
                ? [
                    new TerserPlugin({ parallel: true }),
                    new CssMinimizerPlugin({}),
                ]
                : [],
        },

        module: {
            rules: [
                {
                    test: /\.vue$/,
                    loader: "vue-loader",
                },
                {
                    test: /\.js$/,
                    exclude: /node_modules/,
                    use: ["babel-loader"],
                },
                {
                    test: /\.(sa|sc|c)ss$/,
                    use: [
                        MiniCssExtractPlugin.loader,
                        "css-loader",
                        {
                            loader: "sass-loader",
                            options: {
                                api: "modern-compiler",
                                sassOptions: {
                                    charset: false, // BannerPlugin puts @charset "UTF-8"; at byte 0 with no BOM
                                    silenceDeprecations: ["import"],
                                    // https://github.com/jgthms/bulma/issues/3856
                                    quietDeps: true,
                                },
                            },
                        },
                    ],
                },
                {
                    test: /\.(png|jpg|gif)$/,
                    type: "asset/resource",
                    dependency: { not: ["url"] },
                },
                {
                    test: /\.(woff(2)?|ttf|eot|svg)(\?v=\d+\.\d+\.\d+)?$/,
                    type: "asset/resource",
                    dependency: { not: ["url"] },
                },
            ],
        },

        plugins: [
            new VueLoaderPlugin(),
            new webpack.DefinePlugin({
                __VUE_OPTIONS_API__: JSON.stringify(false),
                __VUE_PROD_DEVTOOLS__: JSON.stringify(false),
                __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: JSON.stringify(false),
            }),
            new MiniCssExtractPlugin({
                filename: prodMode ? "[name].[contenthash].css" : "[name].css",
                chunkFilename: prodMode ? "[id].[contenthash].css" : "[id].css",
            }),
            // Ensure @charset "UTF-8" is byte 0 of every CSS bundle (even when
            // @fontsource CSS or dev comments precede main.scss), preventing
            // FontAwesome PUA glyphs from decoding as Latin-1 mojibake.
            new webpack.BannerPlugin({
                banner: '@charset "UTF-8";',
                raw: true,
                test: /\.css$/,
                stage: webpack.Compilation.PROCESS_ASSETS_STAGE_REPORT,
            }),
            new BundleTracker({
                path: __dirname,
                filename: "webpack-stats.json",
            }),
        ],
    };
};
